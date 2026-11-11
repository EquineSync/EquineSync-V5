"""FF-07-R001: someone on an owner record the horse names owns it, so its owner page and owner requests are theirs, whatever the
account's role. A payer or linked account on that record isn't an owner (founder B7-5), and a minor there writes nothing (C103)."""
from __future__ import annotations

import asyncio
import os

import pytest
from motor.motor_asyncio import AsyncIOMotorClient

from test_c103_minor_owner_writes import BARN, _headers, _person, _seed

CARE_QUESTION = {"request_type": "question", "message": "Is she eating well?"}


def _on_record(db, uid, role="horse_owner", field="user_id", **person):
    """A legacy or imported row: today's routes write no person onto an owner record, and the rules still read them."""
    if not db.users.find_one({"id": uid}):
        db.users.insert_one({**_person(uid, role, minor_status="adult"), **person})
    db.owners.insert_one({"id": f"rec_{uid}", "barn_id": BARN, "name": "Record", field: uid})
    db.horses.insert_one({"id": f"h_{uid}", "barn_id": BARN, "name": f"{uid}'s horse", "status": "active", "owner_id": f"rec_{uid}"})
    return f"h_{uid}"


def _listed(client, uid, role="horse_owner"):
    return {h["id"]: h for h in client.get("/api/owner/horses", headers=_headers(uid, role)).json()["items"]}


def _ask(client, horse, uid, role="horse_owner", request_id="record-ask-0001"):
    return client.post(f"/api/horse-ledger/{horse}/owner-service-requests", headers=_headers(uid, role), json={**CARE_QUESTION, "request_id": request_id})


@pytest.mark.parametrize("role", ["horse_owner", "parent", "rider"])
def test_an_adult_on_an_owner_record_opens_their_horse_and_asks_the_barn(client, isolated_app_database, role):
    db = isolated_app_database
    _seed(db, client)
    horse = _on_record(db, "person", role)
    listed = _listed(client, "person", role)
    assert listed[horse]["owned"] is True
    summary = client.get(f"/api/horse-ledger/{horse}/owner-summary", headers=_headers("person", role))
    assert summary.status_code == 200, summary.text
    assert summary.json()["owner_writes_closed"] is False
    assert summary.json()["transfer_closed"] is True   # no button that can't work
    assert client.get(f"/api/horse-ledger/{horse}/care-plan-changes", headers=_headers("person", role)).status_code == 200
    asked = _ask(client, horse, "person", role)
    assert asked.status_code == 200, asked.text
    assert len(client.get(f"/api/horse-ledger/{horse}/owner-service-requests", headers=_headers("person", role)).json()["items"]) == 1


@pytest.mark.parametrize("record_is", ["an_adults", "a_minors"])
def test_a_payer_on_an_owner_record_gains_nothing(client, isolated_app_database, record_is):
    db = isolated_app_database
    _seed(db, client)
    db.users.insert_one(_person("payer", minor_status="adult"))
    holder = "buyer" if record_is == "an_adults" else "minor"
    db.owners.insert_one({"id": "rec_paid", "barn_id": BARN, "name": "Paid for", "user_id": holder, "account_user_id": "payer"})
    db.horses.insert_one({"id": "h_paid", "barn_id": BARN, "name": "Paid for", "status": "active", "owner_id": "rec_paid"})
    assert "h_paid" not in _listed(client, "payer")
    headers = _headers("payer")
    assert client.get("/api/horse-ledger/h_paid/owner-summary", headers=headers).status_code == 404
    assert client.get("/api/horse-ledger/h_paid/care-plan-changes", headers=headers).status_code == 404
    assert client.get("/api/horse-ledger/h_paid/owner-service-requests", headers=headers).status_code == 404
    assert _ask(client, "h_paid", "payer").status_code == 404


def test_someone_only_linked_as_the_account_gains_nothing(client, isolated_app_database):
    db = isolated_app_database
    _seed(db, client)
    horse = _on_record(db, "account_only", field="account_user_id")
    assert horse not in _listed(client, "account_only")
    assert client.get(f"/api/horse-ledger/{horse}/owner-summary", headers=_headers("account_only")).status_code == 404


@pytest.mark.parametrize("age", ["minor_13_to_17", "unknown"])
def test_a_minor_on_an_owner_record_reads_and_writes_nothing(client, isolated_app_database, age):
    db = isolated_app_database
    _seed(db, client)
    horse = _on_record(db, "kid", minor_status=age)
    assert horse in _listed(client, "kid")
    summary = client.get(f"/api/horse-ledger/{horse}/owner-summary", headers=_headers("kid")).json()
    assert summary["owner_writes_closed"] is True and summary["transfer_closed"] is True
    refused = _ask(client, horse, "kid")
    assert refused.status_code == 403 and refused.json()["detail"] == "A minor can't do this as an owner. Ask your guardian or the barn. If the age on file is wrong, ask the barn to correct it."
    assert db.service_requests.count_documents({"horse_id": horse}) == 0


def test_owners_see_each_others_requests_through_a_record(client, isolated_app_database):
    """Founder C97: requests sit under the person, so the record has to read as its people."""
    db = isolated_app_database
    _seed(db, client)
    horse = _on_record(db, "person")
    db.horses.update_one({"id": horse}, {"$set": {"secondary_owner_ids": ["adult"]}})
    assert _ask(client, horse, "person").status_code == 200
    seen = client.get(f"/api/horse-ledger/{horse}/owner-summary", headers=_headers("adult")).json()["recent_owner_requests"]
    assert len(seen) == 1


def test_the_list_stays_in_their_barn(client, isolated_app_database):
    db = isolated_app_database
    _seed(db, client)
    horse = _on_record(db, "person")
    db.horses.update_one({"id": horse}, {"$set": {"barn_id": "barn_c103_b"}})
    assert horse not in _listed(client, "person")
    assert client.get(f"/api/horse-ledger/{horse}/owner-summary", headers=_headers("person")).status_code == 404


def test_a_barn_manager_on_a_record_keeps_the_staff_preview(client, isolated_app_database):
    db = isolated_app_database
    _seed(db, client)
    db.owners.insert_one({"id": "rec_mgr", "barn_id": BARN, "name": "Manager", "user_id": "manager"})
    db.horses.insert_one({"id": "h_mgr", "barn_id": BARN, "name": "Manager's", "status": "active", "owner_id": "rec_mgr"})
    assert client.get("/api/horse-ledger/h_mgr/owner-summary", headers=_headers("manager", "barn_manager")).status_code == 200


def test_a_payer_doesnt_make_a_minors_record_an_adults(client, isolated_app_database):
    """Founder B7-5: naming a minor's record is refused even with an adult paying for it. An adult on the record stands."""
    from core import leasee_grants as owners
    db = isolated_app_database
    _seed(db, client)
    db.owners.insert_many([{"id": "rec_paid", "barn_id": BARN, "name": "Paid", "user_id": "minor", "account_user_id": "adult"},
                           {"id": "rec_both", "barn_id": BARN, "name": "Both", "user_ids": ["minor", "adult"]}])

    async def names(owner_id):
        mongo = AsyncIOMotorClient(os.environ["MONGO_URL"])
        try:
            return await owners.names_a_minor(mongo[db.name], owner_id, BARN)
        finally:
            mongo.close()
    assert asyncio.run(names("rec_paid")) is True
    assert asyncio.run(names("rec_both")) is False


def _portal_request(client, horse, uid, role, kind="grooming", action="create_owner_request", **fields):
    """The Owner Portal's "Request a service", which goes through the editor command, not the owner page's POST."""
    headers = _headers(uid, role)
    source = client.get("/api/editor-sources/service_request_editor", headers=headers, params={"subject_id": BARN}).json()["source_version"]
    return client.post(f"/api/editor-commands/service_request_editor/{action}", headers=headers, json={
        "request_id": "record-portal-0001", "base_version": source, "context": {"subject_id": BARN, "source_version": "everyday-editor:v1"},
        "data": {"horse_id": horse, "type": kind, "details": "Please", **fields}})


ARENA = {"arena_name": "Indoor", "requested_date": "2026-12-30", "requested_time": "09:00", "rental_duration": "1_hour"}


@pytest.mark.parametrize("role", ["horse_owner", "parent"])
def test_arena_use_from_the_portal_goes_through_for_someone_on_a_record(client, isolated_app_database, role):
    db = isolated_app_database
    _seed(db, client)
    horse = _on_record(db, "person", role)
    asked = _portal_request(client, horse, "person", role, kind="arena_use", action="create", **ARENA)
    assert asked.status_code == 200, asked.text
    assert db.service_requests.count_documents({"horse_id": horse}) == 1


def test_a_rider_on_a_record_requests_through_the_portal(client, isolated_app_database):
    db = isolated_app_database
    _seed(db, client)
    horse = _on_record(db, "person", "rider")
    asked = _portal_request(client, horse, "person", "rider", kind="arena_use", action="create", **ARENA)
    assert asked.status_code == 200, asked.text


@pytest.mark.parametrize("action,kind,fields", [("create_owner_request", "grooming", {}), ("create", "arena_use", ARENA)])
def test_a_minor_on_a_record_is_refused_before_the_receipt(client, isolated_app_database, action, kind, fields):
    """The age is recorded after the record was named, as naming a minor's record is itself refused."""
    from core.editor_commands import COLLECTION as COMMAND_RECEIPTS
    db = isolated_app_database
    _seed(db, client)
    horse = _on_record(db, "kid", minor_status="minor_13_to_17")
    refused = _portal_request(client, horse, "kid", "horse_owner", kind=kind, action=action, **fields)
    assert refused.status_code == 403
    assert refused.json()["detail"] == {"code": "editor_command_rejected", "message": "A minor can't do this as an owner. Ask your guardian or the barn. If the age on file is wrong, ask the barn to correct it."}
    assert db[COMMAND_RECEIPTS].count_documents({}) == 0


@pytest.mark.parametrize("role", ["horse_owner", "parent"])
def test_the_portals_request_works_for_the_horse_it_lists(client, isolated_app_database, role):
    db = isolated_app_database
    _seed(db, client)
    horse = _on_record(db, "person", role)
    assert horse in {h["id"] for h in client.get("/api/owner-portal/horses", headers=_headers("person", role)).json()["items"]}
    asked = _portal_request(client, horse, "person", role)
    assert asked.status_code == 200, asked.text


def test_a_payer_cant_use_the_portals_request(client, isolated_app_database):
    db = isolated_app_database
    _seed(db, client)
    horse = _on_record(db, "account_only", field="account_user_id")
    assert _portal_request(client, horse, "account_only", "horse_owner").status_code == 404


def test_a_guardian_of_unknown_age_on_a_record_still_asks_the_barn(client, isolated_app_database):
    """Their own age doesn't stop them acting for their ward, as may_write_as_owner has it."""
    db = isolated_app_database
    _seed(db, client)
    db.users.update_one({"id": "guardian"}, {"$set": {"minor_status": "unknown"}})
    db.owners.insert_one({"id": "rec_guardian", "barn_id": BARN, "name": "Guardian", "user_id": "guardian"})
    db.horses.insert_one({"id": "h_ward", "barn_id": BARN, "name": "Ward's", "status": "active", "owner_id": "minor", "secondary_owner_ids": ["rec_guardian"]})
    summary = client.get("/api/horse-ledger/h_ward/owner-summary", headers=_headers("guardian", "parent")).json()
    assert summary["owner_writes_closed"] is False
    assert _ask(client, "h_ward", "guardian", "parent").status_code == 200


def test_a_recurring_order_can_name_a_horse_on_their_record_and_never_a_payers(client, isolated_app_database):
    from core import consumable_recommendations as orders
    from fastapi import HTTPException
    db = isolated_app_database
    _seed(db, client)
    horse = _on_record(db, "person")
    paid = _on_record(db, "account_only", field="account_user_id")

    async def named(uid, horse_id):
        mongo = AsyncIOMotorClient(os.environ["MONGO_URL"])
        try:
            return await orders._owned_horse(mongo[db.name], {"id": uid}, horse_id)
        finally:
            mongo.close()
    assert asyncio.run(named("person", horse))["id"] == horse
    with pytest.raises(HTTPException) as refused:
        asyncio.run(named("account_only", paid))
    assert refused.value.status_code == 422


def test_a_known_minor_who_guards_a_co_owner_writes_nothing(client, isolated_app_database):
    """Guardian candidates aren't checked for age, so a 17-year-old can hold a link. It doesn't make them an adult here."""
    db = isolated_app_database
    _seed(db, client)
    db.users.update_one({"id": "guardian"}, {"$set": {"minor_status": "minor_13_to_17"}})
    db.owners.insert_one({"id": "rec_guardian", "barn_id": BARN, "name": "Guardian", "user_id": "guardian"})
    db.horses.insert_one({"id": "h_ward", "barn_id": BARN, "name": "Ward's", "status": "active", "owner_id": "minor", "secondary_owner_ids": ["rec_guardian"]})
    assert client.get("/api/horse-ledger/h_ward/owner-summary", headers=_headers("guardian", "parent")).json()["owner_writes_closed"] is True


def test_a_new_owner_through_a_record_comes_off_the_removed_list(client, isolated_app_database):
    """FD-27 never reaches an owner: the transfer names the record, and the list holds the person."""
    db = isolated_app_database
    _seed(db, client)
    db.owners.insert_one({"id": "rec_new", "barn_id": BARN, "name": "New", "user_id": "buyer"})
    db.horses.update_one({"id": "h_adult"}, {"$set": {"removed_custodian_user_ids": ["buyer"]}})
    done = client.post("/api/horses/h_adult/transfer", headers=_headers("manager", "barn_manager"),
                       json={"to_owner_id": "rec_new", "transfer_status": "completed", "reason": "Sold"})
    assert done.status_code in (200, 201), done.text
    assert db.horses.find_one({"id": "h_adult"})["removed_custodian_user_ids"] == []
    assert "h_adult" in _listed(client, "buyer")
    assert client.get("/api/horse-ledger/h_adult/owner-summary", headers=_headers("buyer")).status_code == 200


@pytest.mark.parametrize("uid,role,horse", [("minor", "horse_owner", "h_minor"), ("guardian", "parent", "h_ward")])
def test_a_refused_owner_request_never_claims_a_receipt(client, isolated_app_database, uid, role, horse):
    """A minor named on the horse, and a minor who guards a co-owner on a legacy record, as the shared refusal runs before the claim."""
    from core.editor_commands import COLLECTION as COMMAND_RECEIPTS
    db = isolated_app_database
    _seed(db, client)
    db.users.update_one({"id": "guardian"}, {"$set": {"minor_status": "minor_13_to_17"}})
    db.owners.insert_one({"id": "rec_guardian", "barn_id": BARN, "name": "Guardian", "user_id": "guardian"})
    db.horses.insert_one({"id": "h_ward", "barn_id": BARN, "name": "Ward's", "status": "active", "owner_id": "minor", "secondary_owner_ids": ["rec_guardian"]})
    refused = _portal_request(client, horse, uid, role)
    assert refused.status_code == 403
    assert refused.json()["detail"]["message"] == "A minor can't do this as an owner. Ask your guardian or the barn. If the age on file is wrong, ask the barn to correct it."
    assert db[COMMAND_RECEIPTS].count_documents({}) == 0
