"""The emergency veterinary authorization on GET /horses and GET /horses/{id}: a row carries it only for a reader its own
route (GET /horses/{id}/emergency-authorization) answers, by that route's rule (resolve_horse_for_reader): the owner, a
minor owner's verified guardian, the minor owner, and barn staff with health:read. Barn staff without health:read (of
the staff roles, barn_owner) get the rest of the row, and a barn owner who owns the horse, or is its minor owner's
verified guardian, keeps it. A provider's rows (provider_horse_view) are unchanged.
In-process, real app and database."""
from __future__ import annotations

import sys
import uuid
from pathlib import Path

import pytest

TESTS = Path(__file__).resolve().parent
if str(TESTS) not in sys.path:
    sys.path.insert(0, str(TESTS))
from test_horse_documents_a9 import _place, _signup, world  # noqa: E402,F401
from test_horse_documents_minor_owner import guardian  # noqa: E402

RECORD = "emergency_vet_authorization"
BODY = {"authorized": True, "max_amount": 500, "call_owner_first": True, "preferred_vet": "Dr Cy Lane"}


def _set(client, world, headers=None, hid=None):
    put = client.put(f"/api/horses/{hid or world['hid']}/emergency-authorization", json=BODY, headers=headers or world["owner"])
    assert put.status_code == 200, put.text


def _staff(client, world, role):
    account = _signup(client)
    _place(world["db"], account["user"]["id"], world["bid"], role)
    return {"Authorization": f"Bearer {account['token']}"}, account["user"]["id"]


def _rows(client, world, headers):
    listed = client.get("/api/horses", headers=headers)
    assert listed.status_code == 200, listed.text
    one = client.get(f"/api/horses/{world['hid']}", headers=headers)
    assert one.status_code == 200, one.text
    return {r["id"]: r for r in listed.json()}, one.json()


def _route_answers(client, world, headers, hid=None):
    return client.get(f"/api/horses/{hid or world['hid']}/emergency-authorization", headers=headers).status_code == 200


@pytest.mark.parametrize("role", ["barn_manager", "trainer", "groom", "working_student", "admin"])
def test_staff_with_health_read_keep_the_record_on_the_horse_rows(client, world, role):
    _set(client, world)
    headers, _ = _staff(client, world, role)
    listed, one = _rows(client, world, headers)
    for row in (listed[world["hid"]], one):
        assert row[RECORD]["authorized"] is True and row[RECORD]["preferred_vet"] == "Dr Cy Lane"
    assert _route_answers(client, world, headers)


def test_barn_staff_without_health_read_get_the_row_without_the_record(client, world):
    _set(client, world)
    headers, _ = _staff(client, world, "barn_owner")
    listed, one = _rows(client, world, headers)
    for row in (listed[world["hid"]], one):
        assert RECORD not in row
        assert row["name"] == "Paper" and row["id"] == world["hid"]          # the rest of the row is unchanged
    assert not _route_answers(client, world, headers)                     # the route's own answer: 404
    assert RECORD in world["db"].horses.find_one({"id": world["hid"]})      # stripped from the answer, never the store


def test_a_barn_owner_keeps_the_record_on_the_horse_they_own_and_not_on_the_others(client, world):
    _set(client, world)
    headers, uid = _staff(client, world, "barn_owner")
    theirs = f"horse_rr_{uuid.uuid4().hex[:8]}"
    world["db"].horses.insert_one({"id": theirs, "barn_id": world["bid"], "name": "Ink", "status": "active", "owner_id": uid,
                                   "_a9_test": True})
    _set(client, world, headers=headers, hid=theirs)
    listed = {r["id"]: r for r in client.get("/api/horses", headers=headers).json()}
    assert listed[theirs][RECORD]["preferred_vet"] == "Dr Cy Lane" and _route_answers(client, world, headers, theirs)
    assert RECORD not in listed[world["hid"]] and not _route_answers(client, world, headers)
    assert client.get(f"/api/horses/{theirs}", headers=headers).json()[RECORD]["authorized"] is True


@pytest.mark.parametrize("field,value", [("primary_owner_id", "uid"), ("owner_user_id", "uid"), ("secondary_owner_ids", ["uid"]),
                                         ("owner_user_ids", ["uid"])])
def test_a_barn_owner_named_as_a_co_owner_keeps_the_record(client, world, field, value):
    headers, uid = _staff(client, world, "barn_owner")
    world["db"].horses.update_one({"id": world["hid"]}, {"$set": {field: [uid] if isinstance(value, list) else uid}})
    _set(client, world)                                          # the owner sets it with the co-owner already named
    listed, one = _rows(client, world, headers)
    for row in (listed[world["hid"]], one):
        assert row[RECORD]["preferred_vet"] == "Dr Cy Lane"
    assert _route_answers(client, world, headers)


def test_a_row_whose_record_ended_is_left_as_it_is(client, world):
    headers, _ = _staff(client, world, "barn_owner")
    world["db"].horses.update_one({"id": world["hid"]}, {"$set": {RECORD: None}})
    listed, one = _rows(client, world, headers)
    for row in (listed[world["hid"]], one):
        assert row[RECORD] is None and row["name"] == "Paper"     # nothing to withhold, so no lookup


def test_a_barn_owner_who_is_the_minor_owners_verified_guardian_keeps_the_record(client, world):
    _set(client, world)
    headers, _ = guardian(client, world, role="barn_owner")
    listed, one = _rows(client, world, headers)
    for row in (listed[world["hid"]], one):
        assert row[RECORD]["preferred_vet"] == "Dr Cy Lane"
    assert _route_answers(client, world, headers)


def test_a_barn_owner_whose_guardian_link_is_not_active_gets_no_record(client, world):
    _set(client, world)
    headers, _ = guardian(client, world, role="barn_owner", status="pending")
    listed, one = _rows(client, world, headers)
    assert RECORD not in listed[world["hid"]] and RECORD not in one
    assert not _route_answers(client, world, headers)


def test_the_owner_reads_the_record_on_their_horse_rows_as_before(client, world):
    _set(client, world)
    listed, one = _rows(client, world, world["owner"])
    for row in (listed[world["hid"]], one):
        assert row[RECORD]["preferred_vet"] == "Dr Cy Lane"


def test_a_providers_horse_rows_are_unchanged(client, world):
    _set(client, world)
    listed = {r["id"]: r for r in client.get("/api/horses", headers=world["prov"]).json()}
    one = client.get(f"/api/horses/{world['hid']}", headers=world["prov"]).json()
    for row in (listed[world["hid"]], one):
        assert row[RECORD]["preferred_vet"] == "Dr Cy Lane"


def test_no_record_stored_means_none_on_any_row(client, world):
    headers, _ = _staff(client, world, "barn_owner")
    for who in (headers, world["mgr"], world["owner"]):
        listed, one = _rows(client, world, who)
        assert RECORD not in listed[world["hid"]] and RECORD not in one
