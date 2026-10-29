"""FF-26-R001: the complete granted-horse roster by location
(core/provider_roster.py, GET /api/service-provider/roster) behind
PROVIDER_FEATURES=location_roster. Real application, normal JWT, test DB."""
import asyncio
import os

import pytest
from motor.motor_asyncio import AsyncIOMotorClient

from core import provider_access
from core import provider_roster
from core.auth import create_token

VET = "roster-vet"
A, B, OFF = "roster-barn-a", "roster-barn-b", "roster-barn-off"


@pytest.fixture
def enabled(monkeypatch):
    monkeypatch.setenv("PROVIDER_FEATURES", "location_roster")


def headers(uid=VET, role="veterinarian"):
    return {"Authorization": "Bearer " + create_token(uid, role, A), "X-Active-Barn": A}


def assignment(horse_id, barn_id, category="vet", **extra):
    return {"id": f"hpa-{horse_id}-{category}", "horse_id": horse_id, "barn_id": barn_id,
            "provider_user_id": VET, "status": "active", "category": category, **extra}


def seed(db):
    db.barns.insert_many([{"id": A, "name": "Alder Barn", "status": "active"},
                          {"id": B, "name": "Birch Barn", "status": "active"},
                          {"id": OFF, "name": "Closed Barn", "status": "disabled"}])
    db.users.insert_one({"id": VET, "barn_id": A, "role": "veterinarian", "full_name": "Roster Vet",
                         "email": "roster-vet@example.invalid", "email_verified": True,
                         "account_status": "active", "role_status": "active"})
    db.horses.insert_many([
        {"id": "h-bella-2", "barn_id": A, "name": "Bella", "owner_id": "o2"},  # stored out of order on purpose
        {"id": "h-bella-1", "barn_id": A, "name": "Bella", "owner_id": "o1"},
        {"id": "h-expired", "barn_id": A, "name": "Expired", "owner_id": "o8"},
        {"id": "h-buyer", "barn_id": A, "name": "Buyer view", "owner_id": "o9"},
        {"id": "h-comet", "barn_id": B, "name": "Comet", "owner_id": "o3", "owner_name": "Private Owner"},
        {"id": "h-moved", "barn_id": B, "name": "Moved", "owner_id": "o4"},
        {"id": "h-off", "barn_id": OFF, "name": "Closed", "owner_id": "o5"},
        {"id": "h-farrier", "barn_id": A, "name": "Shoes", "owner_id": "o6"},
        {"id": "h-other-provider", "barn_id": A, "name": "Not mine", "owner_id": "o7"},
    ])
    db.horse_provider_assignments.insert_many([
        assignment("h-bella-2", A),  # out of order on purpose: the roster sorts by name, then id
        assignment("h-bella-1", A, last_service_date="2026-09-01", next_due_date="2027-03-01"),
        assignment("h-moved", A),  # issued for barn A; the horse is now in B
        assignment("h-off", OFF),
        assignment("h-farrier", A, category="farrier"),  # not a vet category
        {**assignment("h-other-provider", A), "provider_user_id": "someone-else", "id": "hpa-other"},
        {**assignment("h-bella-2", A), "id": "hpa-revoked", "status": "revoked"},
    ])
    db.horse_access_grants.insert_one({
        "id": "hlg-comet", "horse_id": "h-comet", "barn_id": B, "grant_type": "ledger_view",
        "category": "provider", "grantee_user_id": VET, "status": "active", "starts_at": None,
        "ends_at": None, "redactions": ["owner_identity"]})
    db.horse_access_grants.insert_many([
        {"id": "hlg-expired", "horse_id": "h-expired", "barn_id": A, "grant_type": "ledger_view",
         "category": "provider", "grantee_user_id": VET, "status": "active", "starts_at": None,
         "ends_at": "2026-01-01T00:00:00+00:00", "redactions": []},
        {"id": "hlg-buyer", "horse_id": "h-buyer", "barn_id": A, "grant_type": "ledger_view",
         "category": "buyer", "grantee_user_id": VET, "status": "active", "starts_at": None,
         "ends_at": None, "redactions": []}])
    return db


def roster(client, **params):
    return client.get("/api/service-provider/roster", headers=headers(), params=params)


def test_switch_off_is_404(client, isolated_app_database, monkeypatch):
    monkeypatch.delenv("PROVIDER_FEATURES", raising=False)
    seed(isolated_app_database)
    assert roster(client).status_code == 404


def test_roster_groups_every_granted_horse_by_location(client, isolated_app_database, enabled):
    seed(isolated_app_database)
    r = roster(client)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["complete"] is True and body["location_count"] == 2 and body["horse_count"] == 3
    by_barn = {loc["barn_id"]: loc for loc in body["locations"]}
    assert [loc["barn_name"] for loc in body["locations"]] == ["Alder Barn", "Birch Barn"]
    # Two horses called Bella stay two rows, ordered by name then id.
    assert [h["id"] for h in by_barn[A]["horses"]] == ["h-bella-1", "h-bella-2"]
    assert by_barn[A]["horses"][0]["services"] == [
        {"category": "vet", "source": "assignment", "last_service_date": "2026-09-01",
         "next_due_date": "2027-03-01"}]
    # The ledger grant reaches the provider with its identity redaction applied.
    comet = by_barn[B]["horses"][0]
    assert comet["id"] == "h-comet" and comet["services"][0]["source"] == "fd27_grant"
    shown = {h["id"] for loc in body["locations"] for h in loc["horses"]}
    # Not shown: moved away from the granted barn, a disabled barn, another
    # category, another provider's assignment, a revoked assignment.
    assert shown == {"h-bella-1", "h-bella-2", "h-comet"}
    assert "owner_id" not in repr(body) and "Private Owner" not in repr(body)


def test_one_location_can_be_asked_for(client, isolated_app_database, enabled):
    seed(isolated_app_database)
    body = roster(client, barn_id=B).json()
    assert [loc["barn_id"] for loc in body["locations"]] == [B]
    assert roster(client, barn_id="not-mine").json()["locations"] == []


def test_only_providers_read_a_roster(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    db.users.insert_one({"id": "roster-owner", "barn_id": A, "role": "horse_owner", "full_name": "Owner",
                         "email": "roster-owner@example.invalid", "email_verified": True,
                         "account_status": "active", "role_status": "active"})
    r = client.get("/api/service-provider/roster", headers=headers("roster-owner", "horse_owner"))
    assert r.status_code == 403


def test_more_horses_than_the_old_caps_are_all_listed(client, isolated_app_database, enabled):
    """The operating center reads at most 500 horses; the roster reads them all."""
    db = seed(isolated_app_database)
    db.horses.insert_many([{"id": f"h-bulk-{i:04d}", "barn_id": A, "name": f"Bulk {i:04d}"} for i in range(700)])
    db.horse_provider_assignments.insert_many([assignment(f"h-bulk-{i:04d}", A) for i in range(700)])
    body = roster(client).json()
    assert body["horse_count"] == 703
    by_barn = {loc["barn_id"]: loc for loc in body["locations"]}
    assert by_barn[A]["horse_count"] == 702


def test_past_the_ceiling_the_roster_is_refused_not_cut(client, isolated_app_database, enabled, monkeypatch):
    seed(isolated_app_database)
    monkeypatch.setattr(provider_roster, "CEILING", 3)
    r = roster(client)
    assert r.status_code == 503 and r.json()["detail"]["code"] == "roster_too_large"


def test_complete_grants_match_the_shared_resolver_under_its_caps(isolated_app_database):
    db = seed(isolated_app_database)
    user = db.users.find_one({"id": VET}, {"_id": 0})

    async def both():
        motor = AsyncIOMotorClient(os.environ["MONGO_URL"])
        adb = motor[os.environ["DB_NAME"]]
        try:
            return (await provider_access.provider_grants(adb, user),
                    await provider_roster.complete_grants(adb, user))
        finally:
            motor.close()

    shared, complete = asyncio.run(both())
    key = lambda rows: sorted((r["id"], r["horse_id"], r.get("barn_id"), r.get("category")) for r in rows)  # noqa: E731
    assert key(complete) == key(shared)


def test_a_truncated_assignment_read_is_refused_even_with_no_ledger_grants(
        client, isolated_app_database, enabled, monkeypatch):
    db = seed(isolated_app_database)
    db.horse_access_grants.delete_many({})
    monkeypatch.setattr(provider_roster, "CEILING", 4)  # five active assignment rows for this provider
    r = roster(client)
    assert r.status_code == 503 and r.json()["detail"]["code"] == "roster_too_large"


def test_catalog_links_array_links_and_barnless_grants(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    db.service_providers.insert_one({"id": "sp-roster", "provider_user_id": VET, "status": "active"})
    db.horses.insert_many([{"id": "h-catalog", "barn_id": B, "name": "Catalog"},
                           {"id": "h-array", "barn_id": A, "name": "Array"},
                           {"id": "h-nobarn", "barn_id": B, "name": "No barn grant"}])
    db.horse_provider_assignments.insert_many([
        {"id": "hpa-cat", "horse_id": "h-catalog", "barn_id": B, "provider_id": "sp-roster",
         "status": "active", "category": "vet"},
        {"id": "hpa-arr", "horse_id": "h-array", "barn_id": A, "provider_user_ids": [VET],
         "status": "active", "category": "vet"},
        {"id": "hpa-nobarn", "horse_id": "h-nobarn", "provider_user_id": VET, "status": "active",
         "category": "vet"},
    ])
    shown = {h["id"] for loc in roster(client).json()["locations"] for h in loc["horses"]}
    assert {"h-catalog", "h-array", "h-nobarn"} <= shown
    # A grant with no barn follows the horse, and asking for its barn still finds it.
    in_b = {h["id"] for loc in roster(client, barn_id=B).json()["locations"] for h in loc["horses"]}
    assert in_b == {"h-comet", "h-catalog", "h-nobarn"}


def test_only_grants_for_where_the_horse_is_now_describe_its_service(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    db.horse_provider_assignments.insert_one(
        assignment("h-comet", A, next_due_date="2020-01-01") | {"id": "hpa-old-barn"})  # left barn A
    comet = next(h for loc in roster(client).json()["locations"] for h in loc["horses"] if h["id"] == "h-comet")
    assert [s["source"] for s in comet["services"]] == ["fd27_grant"]
