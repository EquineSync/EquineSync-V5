"""Founder C55 (3 Nov 2026), "a, b, and c": barn management, the horse's trainer, a vet with a grant on the horse, and the
owner may all enter medication orders (a minor owner's verified guardian for them). Behind CARE_ORDER_AUTHORS_ENABLED;
off, barn staff enter orders as before. Real app and MongoDB."""
from __future__ import annotations

import pytest

from core import medication_orders as orders
from test_c103_minor_owner_writes import BARN, _headers, _person, _seed

ORDER = {"name": "Bute", "dosage": "1 g", "frequency": "daily"}


@pytest.fixture
def barn(client, isolated_app_database, monkeypatch):   # after the client, which clears the database
    monkeypatch.setenv(orders.AUTHORS_ENV, "1")
    db = isolated_app_database
    _seed(db, client)
    db.users.insert_many([
        _person("coach", "trainer", minor_status="adult"), _person("other_coach", "trainer", minor_status="adult"),
        _person("groom", "groom", minor_status="adult"), _person("owner_boss", "barn_owner", minor_status="adult"),
        _person("vet", "veterinarian", minor_status="adult", barn_id="barn_vet_practice"),
        _person("old_vet", "veterinarian", minor_status="adult", barn_id="barn_vet_practice"),
        _person("farrier", "farrier", minor_status="adult", barn_id="barn_vet_practice"),
        _person("removed_manager", "barn_manager", minor_status="adult")])
    db.horses.update_one({"id": "h_adult"}, {"$set": {"trainer_id": "coach", "removed_custodian_user_ids": ["removed_manager"]}})
    for grantee, status in (("vet", "active"), ("old_vet", "revoked"), ("farrier", "active")):
        db.horse_access_grants.insert_one({"id": f"g_{grantee}", "horse_id": "h_adult", "barn_id": BARN,
                                           "grant_type": "ledger_view", "category": "provider",
                                           "grantee_user_id": grantee, "status": status})
    return db


def _order(client, uid, role, horse="h_adult"):
    return client.post("/api/medications", headers=_headers(uid, role), json={"horse_id": horse, **ORDER})


def _basis(db, order_id):
    row = db.audit_log.find_one({"action": "medication.order_created", "resource_id": order_id}, {"_id": 0})
    return row["metadata"].get("author_basis")


@pytest.mark.parametrize("uid,role,horse,basis", [
    ("manager", "barn_manager", "h_adult", "management"),
    ("owner_boss", "barn_owner", "h_adult", "management"),
    ("coach", "trainer", "h_adult", "trainer"),
    ("vet", "veterinarian", "h_adult", "vet"),
    ("adult", "horse_owner", "h_adult", "owner_side"),
    ("guardian", "parent", "h_minor", "owner_side"),   # the minor owner's verified guardian
])
def test_each_author_c55_names_enters_an_order_in_the_horses_barn(client, barn, uid, role, horse, basis):
    made = _order(client, uid, role, horse)
    assert made.status_code == 200, made.text
    stored = barn.medications.find_one({"id": made.json()["id"]}, {"_id": 0})
    assert stored["barn_id"] == BARN   # the horse's barn, whatever barn the person belongs to
    assert stored["created_by_user_id"] == uid
    assert _basis(barn, made.json()["id"]) == basis


@pytest.mark.parametrize("uid,role", [("groom", "groom"), ("other_coach", "trainer")])
def test_barn_staff_c55_does_not_name_are_refused(client, barn, uid, role):
    refused = _order(client, uid, role)
    assert (refused.status_code, refused.json()["detail"]) == (403, orders.NOT_AN_AUTHOR)
    assert barn.medications.count_documents({}) == 0


@pytest.mark.parametrize("uid,role", [("old_vet", "veterinarian"), ("farrier", "farrier"), ("stranger", "parent"),
                                      ("removed_manager", "barn_manager"), ("buyer", "horse_owner")])
def test_anyone_else_finds_no_horse(client, barn, uid, role):
    refused = _order(client, uid, role)
    assert (refused.status_code, refused.json()["detail"]) == (404, "Horse not found")
    assert barn.medications.count_documents({}) == 0


def test_with_the_switch_off_barn_staff_enter_orders_as_before(client, barn, monkeypatch):
    monkeypatch.delenv(orders.AUTHORS_ENV)
    assert _order(client, "groom", "groom").status_code == 200
    owner = _order(client, "adult", "horse_owner")
    assert (owner.status_code, owner.json()["detail"]) == (403, "Only barn staff record care entries")
    vet = _order(client, "vet", "veterinarian")
    assert vet.status_code == 403


def test_a_recommendation_accepted_by_management_still_orders_once(client, barn):
    import asyncio
    import os
    from motor.motor_asyncio import AsyncIOMotorClient
    source = {"kind": "provider_recommendation", "id": "rec-9", "provider_user_id": "vet"}
    manager = {"id": "manager", "role": "barn_manager", "barn_id": BARN, "full_name": "manager"}

    async def go():
        mongo = AsyncIOMotorClient(os.environ["MONGO_URL"])
        try:
            first = await orders.create_medication_order(mongo[barn.name], manager, horse={"id": "h_adult"},
                                                         fields=dict(ORDER), source=source)
            again = await orders.create_medication_order(mongo[barn.name], manager, horse={"id": "h_adult"},
                                                         fields=dict(ORDER), source=source)
            return first, again
        finally:
            mongo.close()
    first, again = asyncio.run(go())
    assert first == again and barn.medications.count_documents({}) == 1
    assert first["barn_id"] == BARN and first["source"] == {"kind": "provider_recommendation", "id": "rec-9"}
