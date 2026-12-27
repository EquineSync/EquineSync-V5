"""The emergency veterinary authorization on every horse answer a barn reader gets (GET /horses, GET /horses/{id} and
the PATCH /horses/{id} answer): it carries the record exactly when the record's own route (GET
/horses/{id}/emergency-authorization) answers that reader, by one rule (core.horse_documents.emergency_record_reader):
the owner, a minor owner's verified guardian, the minor owner, and barn staff with health:read. Barn staff without
health:read (of the staff roles, barn_owner), a rider and a lessee get the rest of the row, and a barn owner who owns
the horse, or is its minor owner's verified guardian, keeps it. A provider's rows (provider_horse_view) are unchanged.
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

from core import care_document_review  # noqa: E402
from core.horse_scope import REMOVED_FIELD  # noqa: E402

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


def _member(client, world, role):
    account = _signup(client)
    _place(world["db"], account["user"]["id"], world["bid"], role)
    return {"Authorization": f"Bearer {account['token']}"}, account["user"]["id"]


def _rider(client, world):
    headers, uid = _member(client, world, "rider")
    world["db"].horses.update_one({"id": world["hid"]}, {"$set": {"rider_user_id": uid}})
    return headers, uid


def _lessee(client, world):
    """A rider who leases the horse: listed on it, with an active lease (core.leasee_grants.leased_horse_ids)."""
    headers, uid = _member(client, world, "rider")
    world["db"].horses.update_one({"id": world["hid"]}, {"$set": {"lessee_user_ids": [uid]}})
    world["db"].horse_access_grants.insert_one({"id": f"lease_{uuid.uuid4().hex[:8]}", "horse_id": world["hid"],
                                                "barn_id": world["bid"], "grant_type": "lessee", "grantee_user_id": uid,
                                                "status": "active", "_a9_test": True})
    return headers, uid


@pytest.mark.parametrize("make", [_rider, _lessee], ids=["rider", "lessee"])
def test_a_rider_or_a_lessee_gets_their_horse_row_without_the_record(client, world, make):
    _set(client, world)
    headers, _ = make(client, world)
    listed, one = _rows(client, world, headers)
    for row in (listed[world["hid"]], one):
        assert RECORD not in row
        assert row["name"] == "Paper" and "member_view" not in row    # their own horse's row, the rest of it unchanged
    assert not _route_answers(client, world, headers)
    assert world["db"].horses.find_one({"id": world["hid"]})[RECORD] is not None


def test_a_fellow_members_shared_rows_are_never_judged_for_the_record(client, world, monkeypatch):
    """Sharing runs first: a fellow member's row is cut to what the owner shares, which never holds the record, so the
    record's rule is not asked about it (each ask can cost a guardian several reads)."""
    from core import horse_documents
    _set(client, world)
    asked, real = [], horse_documents.reads_emergency_record

    async def counted(db, user, row, **kwargs):
        asked.append(row["id"])
        return await real(db, user, row, **kwargs)
    monkeypatch.setattr(horse_documents, "reads_emergency_record", counted)
    listed, one = _rows(client, world, world["other"])
    assert listed[world["hid"]]["member_view"] is True and one["member_view"] is True
    assert RECORD not in listed[world["hid"]] and RECORD not in one
    assert asked == []
    _rows(client, world, world["owner"])            # the owner's own row is judged, so the count above is a real one
    assert asked == [world["hid"], world["hid"]]


@pytest.mark.parametrize("who,keeps", [("barn_owner", False), ("barn_manager", True), ("trainer", True),
                                       ("owner", True)])
def test_the_patch_answer_carries_the_record_only_for_its_readers(client, world, who, keeps):
    _set(client, world)
    headers = world["owner"] if who == "owner" else _staff(client, world, who)[0]
    answer = client.patch(f"/api/horses/{world['hid']}", json={"stall": "B2"}, headers=headers)
    assert answer.status_code == 200, answer.text
    assert answer.json()["stall"] == "B2"                                  # the edit itself, as before
    assert (RECORD in answer.json()) is keeps and _route_answers(client, world, headers) is keeps
    if keeps:
        assert answer.json()[RECORD]["preferred_vet"] == "Dr Cy Lane"
    assert world["db"].horses.find_one({"id": world["hid"]})[RECORD] is not None   # the answer only, never the store


def _co_owner(client, world):
    headers, uid = _staff(client, world, "barn_owner")
    world["db"].horses.update_one({"id": world["hid"]}, {"$set": {"secondary_owner_ids": [uid]}})
    _set(client, world)                                                    # set again with the co-owner named
    return headers


def _removed(client, world):
    headers, uid = _staff(client, world, "barn_manager")
    world["db"].horses.update_one({"id": world["hid"]}, {"$set": {REMOVED_FIELD: [uid]}})
    return headers


def _minor_owner(client, world):
    guardian(client, world)                                                # makes the owner a known minor
    return world["owner"]


def _as_staff(role):
    return lambda client, world: _staff(client, world, role)[0]


def _reviewer(client, world):
    """A barn owner the horse's owner lets review its health documents (FF-10-R007): the route never opts into that."""
    headers, _ = _staff(client, world, "barn_owner")
    world["db"].horse_health_review_grants.insert_one({
        "id": f"hrg_{uuid.uuid4().hex[:8]}", "barn_id": world["bid"], "horse_id": world["hid"], "granted": True,
        "set_by_user_id": world["owner_id"], "version": 1})
    return headers


# Every kind of reader, set up after the owner sets the record. The route answers those in ADMITTED, and no others.
READERS = {
    "owner": lambda client, world: world["owner"],
    "minor owner": _minor_owner,
    "minor owner's guardian": lambda client, world: guardian(client, world)[0],
    "barn owner who is the guardian": lambda client, world: guardian(client, world, role="barn_owner")[0],
    **{role: _as_staff(role) for role in ("barn_manager", "trainer", "groom", "working_student", "admin")},
    "barn owner who is a co-owner": _co_owner,
    "provider": lambda client, world: world["prov"],
    "barn_owner": _as_staff("barn_owner"),
    "barn owner with a pending guardian link": lambda client, world: guardian(client, world, role="barn_owner",
                                                                              status="pending")[0],
    "barn owner who may review its documents": _reviewer,
    "staff removed from the horse": _removed,
    "rider": lambda client, world: _rider(client, world)[0],
    "lessee": lambda client, world: _lessee(client, world)[0],
    "fellow barn member": lambda client, world: world["other"],
}
ADMITTED = {"owner", "minor owner", "minor owner's guardian", "barn owner who is the guardian", "barn_manager",
            "trainer", "groom", "working_student", "admin", "barn owner who is a co-owner", "provider"}
# Refused readers who still get the horse's row, so the test shows the record taken off it, not a row withheld.
SEE_THE_ROW = {"barn_owner", "barn owner with a pending guardian link", "barn owner who may review its documents",
               "rider", "lessee"}
# Those who edit the horse by role or as its owner (horse_profile_writes.require_profile_edit), so their PATCH answer
# is one of those checked, whether the route answers them or not.
EDIT_IT = {"owner", "minor owner's guardian", "barn owner who is the guardian", "barn_manager", "trainer", "admin",
           "barn owner who is a co-owner", "barn_owner", "barn owner with a pending guardian link",
           "barn owner who may review its documents"}


def _horse_answers(client, world, headers):
    """Each horse answer this reader gets: its row in GET /horses, GET /horses/{id}, and a PATCH they may make."""
    seen = []
    listed = client.get("/api/horses", headers=headers)
    if listed.status_code == 200:
        seen += [("list", row) for row in listed.json() if row.get("id") == world["hid"]]
    for name, answer in (("one", client.get(f"/api/horses/{world['hid']}", headers=headers)),
                         ("patch", client.patch(f"/api/horses/{world['hid']}", json={"stall": "C3"}, headers=headers))):
        if answer.status_code == 200:
            seen.append((name, answer.json()))
    return seen


@pytest.mark.parametrize("reader", list(READERS))
def test_a_horse_answer_carries_the_record_exactly_when_its_route_answers_that_reader(client, world, monkeypatch,
                                                                                     reader):
    monkeypatch.setenv(care_document_review.ENV, "1")           # document review on, which the route never opts into
    _set(client, world)
    headers = READERS[reader](client, world)
    answers = _route_answers(client, world, headers)
    assert answers is (reader in ADMITTED)
    seen = _horse_answers(client, world, headers)
    assert {name: RECORD in row for name, row in seen} == {name: answers for name, _ in seen}
    if answers:
        assert {"list", "one"} <= {name for name, _ in seen}
        assert all(row[RECORD]["preferred_vet"] == "Dr Cy Lane" for _, row in seen)
    if reader in SEE_THE_ROW:
        assert {"list", "one"} <= {name for name, _ in seen}
    if reader in EDIT_IT:
        assert "patch" in {name for name, _ in seen}
    if reader == "staff removed from the horse":
        assert seen == []
    if reader == "fellow barn member":
        assert seen and all(row.get("member_view") is True for _, row in seen)
