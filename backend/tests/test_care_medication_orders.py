"""The one medication-order path (core/medication_orders.py). POST /api/medications calls it, and so will an accepted
provider recommendation (founder 20b, lead ruling 9 Nov 2026): Care's rules apply, a retry makes no second order, and
no dose is ever recorded."""
from __future__ import annotations

import asyncio
import os

import pytest
from fastapi import HTTPException
from motor.motor_asyncio import AsyncIOMotorClient

from core import medication_orders
from test_c103_minor_owner_writes import BARN, _headers, _person, _seed

ORDER = {"name": "Bute", "dosage": "1 g", "frequency": "daily"}
MANAGER = {"id": "manager", "role": "barn_manager", "barn_id": BARN, "full_name": "manager"}
SOURCE = {"kind": "provider_recommendation", "id": "rec-1", "provider_user_id": "vet-1"}
STORED = {"kind": "provider_recommendation", "id": "rec-1"}   # what the row keeps: never the provider's account id


def _run(db, *calls):
    """Run core calls on a Motor handle to the test database; each call is (actor, kwargs)."""
    async def go():
        mongo = AsyncIOMotorClient(os.environ["MONGO_URL"])
        try:
            outcomes = []
            for actor, kwargs in calls:
                try:
                    outcomes.append(await medication_orders.create_medication_order(mongo[db.name], actor, **kwargs))
                except (HTTPException, ValueError) as error:
                    outcomes.append(error)
            return outcomes
        finally:
            mongo.close()
    return asyncio.run(go())


def _order(horse="h_adult", source=SOURCE, **fields):
    return {"horse": {"id": horse}, "fields": {**ORDER, **fields}, "source": source}


def _audits(db):
    return list(db.audit_log.find({"action": "medication.order_created"}, {"_id": 0}))


def test_the_route_returns_what_it_did_and_records_one_audit(client, isolated_app_database):
    db = isolated_app_database
    _seed(db, client)
    made = client.post("/api/medications", headers=_headers("manager", "barn_manager"), json={"horse_id": "h_adult", **ORDER})
    assert made.status_code == 200, made.text
    body = made.json()
    assert {k: body[k] for k in ("horse_id", "name", "dosage", "frequency", "route", "times", "barn_id")} == {
        "horse_id": "h_adult", "name": "Bute", "dosage": "1 g", "frequency": "daily", "route": None, "times": [],
        "barn_id": BARN}
    assert body["created_by_user_id"] == "manager" and "source" not in body
    stored = db.medications.find_one({"id": body["id"]}, {"_id": 0})
    assert "source" not in stored and stored["barn_id"] == BARN
    audits = _audits(db)
    assert len(audits) == 1 and audits[0]["resource_id"] == body["id"]
    assert db.medication_logs.count_documents({}) == 0


@pytest.mark.parametrize("route,stored", [(None, None), ("", None), ("   ", None), (" IV ", "IV"), ("topical", "topical")])
def test_the_route_is_what_the_person_entered_and_never_filled_in(client, isolated_app_database, route, stored):
    """Founder C54 (3 Nov 2026): order fields stay optional and no value is filled in for the person ("oral" was)."""
    db = isolated_app_database
    _seed(db, client)
    sent = {"horse_id": "h_adult", **ORDER, **({} if route is None else {"route": route})}
    made = client.post("/api/medications", headers=_headers("manager", "barn_manager"), json=sent)
    assert made.status_code == 200, made.text
    assert made.json()["route"] == stored
    assert db.medications.find_one({"id": made.json()["id"]}, {"_id": 0})["route"] == stored


def test_a_recommendation_without_a_route_orders_none(client, isolated_app_database):
    db = isolated_app_database
    _seed(db, client)
    (made,) = _run(db, (MANAGER, _order()))
    assert made["route"] is None


@pytest.mark.parametrize("body,detail", [
    ({**ORDER, "dosage": "a little"}, "Medication dosage must be numeric with a supported unit"),
])
def test_the_route_keeps_its_refusals(client, isolated_app_database, body, detail):
    db = isolated_app_database
    _seed(db, client)
    refused = client.post("/api/medications", headers=_headers("manager", "barn_manager"), json={"horse_id": "h_adult", **body})
    assert (refused.status_code, refused.json()["detail"]) == (422, detail)
    owner = client.post("/api/medications", headers=_headers("adult"), json={"horse_id": "h_adult", **ORDER})
    assert (owner.status_code, owner.json()["detail"]) == (403, "Only barn staff record care entries")
    assert db.medications.count_documents({}) == 0 and _audits(db) == []


def test_a_recommendation_makes_one_order_however_often_it_is_retried(client, isolated_app_database):
    db = isolated_app_database
    _seed(db, client)
    first, again = _run(db, (MANAGER, _order()), (MANAGER, _order(dosage="2 g")))
    assert first["source"] == STORED and first["created_by_user_id"] == "manager" and first["barn_id"] == BARN
    # the provider's account id is checked, never stored or returned (lead's ruling, 11 Nov 2026)
    assert "provider_user_id" not in str(first) and "vet-1" not in str(first)
    assert "vet-1" not in str(db.medications.find_one({}, {"_id": 0}))
    assert again == first   # the stored order, not the retry's fields
    assert db.medications.count_documents({}) == 1
    assert len(_audits(db)) == 1 and _audits(db)[0]["metadata"]["source_id"] == "rec-1"
    assert db.medication_logs.count_documents({}) == 0
    assert "created_by_role" not in first and "created_by_org" not in first   # the snapshot is stored, not returned


def test_retries_at_the_same_moment_still_make_one_order(client, isolated_app_database):
    db = isolated_app_database
    _seed(db, client)

    async def together():
        mongo = AsyncIOMotorClient(os.environ["MONGO_URL"])
        try:
            return await asyncio.gather(*[medication_orders.create_medication_order(mongo[db.name], MANAGER, **_order())
                                          for _ in range(5)])
        finally:
            mongo.close()
    made = asyncio.run(together())
    assert len({row["id"] for row in made}) == 1
    assert db.medications.count_documents({}) == 1
    assert len(_audits(db)) == 1 and db.medication_logs.count_documents({}) == 0   # the losers wrote nothing


def test_one_recommendation_never_orders_for_a_second_horse(client, isolated_app_database):
    db = isolated_app_database
    _seed(db, client)
    _first, other = _run(db, (MANAGER, _order()), (MANAGER, _order(horse="h_minor")))
    assert (other.status_code, other.detail) == (409, "This recommendation already made a medication order for another horse")
    assert db.medications.count_documents({}) == 1


def test_a_retry_after_the_horse_moved_never_hands_over_the_old_barns_order(client, isolated_app_database):
    db = isolated_app_database
    _seed(db, client)
    db.medications.insert_one({"id": "old", "horse_id": "h_adult", "barn_id": "barn_c103_b", **ORDER, "source": STORED})
    (refused,) = _run(db, (MANAGER, _order()))
    assert (refused.status_code, refused.detail) == (409, "This recommendation already made a medication order in another barn")
    assert db.medications.count_documents({}) == 1


@pytest.mark.parametrize("fields,detail", [
    ({"instructions": "with feed"}, "Medication field not recognised: instructions"),
    ({"horse_id": "h_minor"}, "Medication field not recognised: horse_id"),
    ({"dosage": "some"}, "Medication dosage must be numeric with a supported unit"),
    ({"name": None}, "Medication name is not valid"),
])
def test_a_recommendation_meets_cares_validation(client, isolated_app_database, fields, detail):
    db = isolated_app_database
    _seed(db, client)
    (refused,) = _run(db, (MANAGER, _order(**fields)))
    assert (refused.status_code, refused.detail) == (422, detail)
    assert db.medications.count_documents({}) == 0


def test_a_missing_field_is_named(client, isolated_app_database):
    db = isolated_app_database
    _seed(db, client)
    (refused,) = _run(db, (MANAGER, {"horse": {"id": "h_adult"}, "fields": {"name": "Bute", "dosage": "1 g"},
                                     "source": SOURCE}))
    assert (refused.status_code, refused.detail) == (422, "Medication frequency is required")


@pytest.mark.parametrize("actor,status,detail", [
    ({"id": "vet-1", "role": "veterinarian", "barn_id": BARN}, 403,
     "Service providers must use provider visit notes for RF10 care entries"),
    ({"id": "adult", "role": "horse_owner", "barn_id": BARN}, 403, "Only barn staff record care entries"),
    ({"id": "elsewhere", "role": "barn_manager", "barn_id": "barn_c103_b"}, 404, "Horse not found"),
    ({"id": "removed", "role": "barn_manager", "barn_id": BARN}, 404, "Horse not found"),
])
def test_only_staff_who_can_reach_the_horse_order_for_it(client, isolated_app_database, actor, status, detail):
    db = isolated_app_database
    _seed(db, client)
    db.users.insert_many([_person("elsewhere", "barn_manager", barn_id="barn_c103_b"), _person("removed", "barn_manager")])
    db.horses.update_one({"id": "h_adult"}, {"$set": {"removed_custodian_user_ids": ["removed"]}})
    (refused,) = _run(db, (actor, _order()))
    assert (refused.status_code, refused.detail) == (status, detail)
    assert db.medications.count_documents({}) == 0 and _audits(db) == []


@pytest.mark.parametrize("source", [
    {"kind": "something_else", "id": "rec-1", "provider_user_id": "vet-1"},
    {"kind": "provider_recommendation", "id": "", "provider_user_id": "vet-1"},
    {"kind": "provider_recommendation", "id": "rec-1"},
])
def test_a_malformed_source_is_a_callers_bug(client, isolated_app_database, source):
    db = isolated_app_database
    _seed(db, client)
    (refused,) = _run(db, (MANAGER, _order(source=source)))
    assert isinstance(refused, ValueError)
    assert db.medications.count_documents({}) == 0


def test_the_order_path_never_names_a_dose_write():
    """No dose: the module writes the medications collection only, and the route is one call into it."""
    from pathlib import Path
    backend = Path(__file__).resolve().parents[1]
    text = (backend / "core" / "medication_orders.py").read_text()
    code = text.split('"""', 2)[2]   # past the module docstring, which names the dose route it never calls
    assert "medication_logs" not in code and "medication-logs" not in code
    assert code.count("db.medications.insert_one(") == 1
    care = (backend / "routes" / "care.py").read_text()
    assert care.count("medication_orders.create_medication_order(") == 1
    assert "db.medications.insert_one(" not in care
