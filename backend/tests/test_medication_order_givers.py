"""C54 and C56 (3 Nov 2026): an order names who may give it, from the people who may give the horse's doses, and nobody
is named for the person; a dose of an order that names givers is checked again when it is recorded. Behind
CARE_ORDER_GIVERS_ENABLED (core/medication_givers). What a dose by someone the order doesn't name does, and what an order
that names no one allows, are not decided: both record as before. Real app and MongoDB."""
from __future__ import annotations

import asyncio
import os
import uuid
from datetime import datetime, timezone

import pytest

from core import medication_givers as givers
from core import medication_orders as orders
from test_c103_minor_owner_writes import BARN, _headers, _person, _seed

ORDER = {"name": "Bute", "dosage": "1 g", "frequency": "daily"}
STAFF = {"manager": "barn_manager", "groom": "groom", "coach": "trainer", "student": "working_student"}


@pytest.fixture
def barn(client, isolated_app_database, monkeypatch):   # after the client, which clears the database
    monkeypatch.setenv(givers.GIVERS_ENV, "1")
    db = isolated_app_database
    _seed(db, client)   # manager (barn_manager), adult owns h_adult, the minor owns h_minor with a verified guardian
    db.users.insert_many([
        _person("groom", "groom", minor_status="adult"), _person("coach", "trainer", minor_status="adult"),
        _person("student", "working_student", minor_status="adult"),
        _person("removed_manager", "barn_manager", minor_status="adult"),
        _person("closed_groom", "groom", minor_status="adult", account_status="closed"),
        _person("elsewhere_manager", "barn_manager", minor_status="adult", barn_id="barn_c103_b")])
    db.horses.update_one({"id": "h_adult"}, {"$set": {"trainer_id": "coach",
                                                     "removed_custodian_user_ids": ["removed_manager"]}})
    return db


def _order(client, horse="h_adult", uid="manager", role="barn_manager", **extra):
    return client.post("/api/medications", headers=_headers(uid, role), json={"horse_id": horse, **ORDER, **extra})


def _dose(client, order_id, uid, role, **extra):
    body = {"medication_id": order_id, "scheduled_time": "2026-12-20T08:00:00+00:00", "status": "given", **extra}
    return client.post("/api/medication-logs", headers=_headers(uid, role), json=body)


def _run(db, coroutine_for):
    from motor.motor_asyncio import AsyncIOMotorClient

    async def go():
        mongo = AsyncIOMotorClient(os.environ["MONGO_URL"])
        try:
            return await coroutine_for(mongo[db.name])
        finally:
            mongo.close()
    return asyncio.run(go())


# --- the field --------------------------------------------------------------------------------------------------------

def test_an_order_names_who_may_give_it(client, barn):
    made = _order(client, givers=["groom", "coach", "adult", "groom"])
    assert made.status_code == 200, made.text
    assert made.json()["givers"] == ["adult", "coach", "groom"]   # each once, in a stable order
    assert barn.medications.find_one({"id": made.json()["id"]})["givers"] == ["adult", "coach", "groom"]


@pytest.mark.parametrize("sent", [{}, {"givers": None}, {"givers": []}])
def test_nobody_is_named_for_the_person(client, barn, sent):
    made = _order(client, **sent)
    assert made.status_code == 200, made.text
    assert "givers" not in barn.medications.find_one({"id": made.json()["id"]})


def test_with_the_switch_off_givers_are_ignored(client, barn, monkeypatch):
    monkeypatch.delenv(givers.GIVERS_ENV)
    made = _order(client, givers=["groom", "nobody_at_all"])
    assert made.status_code == 200, made.text
    assert "givers" not in barn.medications.find_one({"id": made.json()["id"]})


@pytest.mark.parametrize("horse,uid", [
    ("h_adult", "stranger"),            # a parent with no tie to the horse
    ("h_adult", "elsewhere_manager"),   # management of another barn
    ("h_adult", "removed_manager"),     # someone the owner removed from the horse
    ("h_adult", "closed_groom"),        # an ended account
    ("h_adult", "nobody_at_all"),       # no such person
    ("h_minor", "minor"),               # a minor owner: their guardian is the owner side (C55)
])
def test_someone_who_may_not_give_its_doses_is_refused(client, barn, horse, uid):
    refused = _order(client, horse, givers=["groom", uid])
    assert (refused.status_code, refused.json()["detail"]) == (422, givers.NOT_A_GIVER)
    assert barn.medications.count_documents({}) == 0


@pytest.mark.parametrize("horse,uid", [("h_adult", "adult"), ("h_minor", "guardian"), ("h_adult", "manager"),
                                       ("h_adult", "student"), ("h_adult", "coach")])
def test_the_owner_side_management_staff_and_the_trainer_may_be_named(client, barn, horse, uid):
    made = _order(client, horse, givers=[uid])
    assert made.status_code == 200, made.text
    assert made.json()["givers"] == [uid]


@pytest.mark.parametrize("value", ["groom", [1], [""], [" groom"], {"id": "groom"},
                                   [f"g{i}" for i in range(givers.MAX_GIVERS + 1)]])
def test_givers_of_another_shape_are_refused(client, barn, value):
    refused = _order(client, givers=value)
    assert (refused.status_code, refused.json()["detail"]) == (422, givers.GIVERS_INVALID)
    assert barn.medications.count_documents({}) == 0


def test_the_form_offers_the_pool_with_nobody_chosen(client, barn, monkeypatch):
    monkeypatch.setenv(orders.QUICK_ENTRY_ENV, "1")
    answer = client.get("/api/care/order-entry", params={"horse_id": "h_adult"},
                        headers=_headers("manager", "barn_manager"))
    assert answer.status_code == 200, answer.text
    offered = {p["id"]: p for p in answer.json()["givers"]}
    assert set(offered) == {"adult", "coach", "groom", "manager", "student"}
    assert offered["groom"]["name"] == "groom" and offered["manager"]["role"]
    assert not any(p.get("chosen") for p in answer.json()["givers"])
    monkeypatch.delenv(givers.GIVERS_ENV)
    off = client.get("/api/care/order-entry", params={"horse_id": "h_adult"}, headers=_headers("manager", "barn_manager"))
    assert off.status_code == 200 and "givers" not in off.json()


def test_a_retry_naming_other_givers_is_another_order(client, barn, monkeypatch):
    monkeypatch.setenv(orders.OPERATIONS_ENV, "1")
    request = uuid.uuid4().hex
    first = _order(client, givers=["groom"], request_id=request)
    assert first.status_code == 200, first.text
    again = _order(client, givers=["groom"], request_id=request)
    assert (again.status_code, again.json()["id"]) == (200, first.json()["id"])
    other = _order(client, givers=["coach"], request_id=request)
    assert other.status_code == 409 and other.json()["detail"]["code"] == orders.REQUEST_REUSED_CODE
    assert barn.medications.count_documents({}) == 1


def test_an_order_naming_no_one_keeps_its_fingerprint():
    order = {"horse_id": "h", **ORDER, "route": None, "times": []}
    assert orders._fingerprint(order) == orders._fingerprint({**order, "givers": None})
    assert orders._fingerprint(order) != orders._fingerprint({**order, "givers": ["groom"]})


@pytest.mark.parametrize("payload,problem", [
    ({"form": {"name": "", "givers": ["groom"]}}, False),
    ({"form": {"givers": "groom"}}, True),
    ({"form": {"givers": [1]}}, True),
    ({"submission": {"body": {**ORDER, "givers": ["groom"]}}}, False),
    ({"submission": {"body": {**ORDER, "givers": [None]}}}, True),
])
def test_a_private_draft_keeps_the_forms_givers(payload, problem):
    assert (orders.draft_problem(payload) is not None) is problem


# --- the check, as each dose is recorded ------------------------------------------------------------------------------

def test_a_dose_by_a_named_giver_records_the_check(client, barn):
    order = _order(client, givers=["groom"]).json()
    dose = _dose(client, order["id"], "groom", "groom")
    assert dose.status_code == 200, dose.text
    assert barn.medication_logs.find_one({"id": dose.json()["id"]})["giver_check"] == givers.NAMED


@pytest.mark.parametrize("named", [["coach"], None])
def test_a_dose_by_someone_else_or_of_an_order_naming_no_one_records_as_before(client, barn, named):
    order = _order(client, **({"givers": named} if named else {})).json()
    dose = _dose(client, order["id"], "groom", "groom")
    assert dose.status_code == 200, dose.text   # not decided: recorded as before, without the check
    assert "giver_check" not in barn.medication_logs.find_one({"id": dose.json()["id"]})


def test_with_the_switch_off_no_dose_is_checked(client, barn, monkeypatch):
    order = _order(client, givers=["groom"]).json()
    monkeypatch.delenv(givers.GIVERS_ENV)
    dose = _dose(client, order["id"], "groom", "groom")
    assert dose.status_code == 200 and "giver_check" not in barn.medication_logs.find_one({"id": dose.json()["id"]})


def test_a_queued_dose_replayed_by_a_named_giver_records_the_check(client, barn):
    order = _order(client, givers=["groom"]).json()
    queued = datetime.now(timezone.utc).isoformat()
    dose = _dose(client, order["id"], "groom", "groom", client_write_id=f"cw-{uuid.uuid4().hex}", queued_at=queued)
    assert dose.status_code == 200, dose.text
    assert barn.medication_logs.find_one({"id": dose.json()["id"]})["giver_check"] == givers.NAMED


def _held(client, barn, order_id, uid, role):
    """A queued dose by ``uid`` held behind another dose of the same slot, as a sync conflict."""
    slot = "2026-12-20T08:00:00+00:00"
    first = _dose(client, order_id, "manager", "barn_manager", client_write_id=f"cw-{uuid.uuid4().hex}", queued_at=slot)
    assert first.status_code == 200, first.text
    held = _dose(client, order_id, uid, role, client_write_id=f"cw-{uuid.uuid4().hex}", queued_at=slot)
    assert held.status_code == 202, held.text
    return held.json()["sync_conflict_id"]


def _resolve(client, conflict_id):
    resolved = client.post(f"/api/sync-conflicts/{conflict_id}/resolve", json={"decision": "both_distinct"},
                           headers=_headers("manager", "barn_manager"))
    assert resolved.status_code == 200, resolved.text


def test_a_held_queued_dose_written_on_resolve_is_checked_for_the_person_who_queued_it(client, barn):
    order = _order(client, givers=["groom"]).json()
    _resolve(client, _held(client, barn, order["id"], "groom", "groom"))
    written = barn.medication_logs.find_one({"written_from_sync_conflict_id": {"$exists": True}})
    assert written["completed_by"] == "groom" and written["giver_check"] == givers.NAMED


def test_a_named_giver_who_no_longer_qualifies_when_the_held_dose_is_written_is_not_checked_in(client, barn):
    order = _order(client, givers=["groom"]).json()
    conflict = _held(client, barn, order["id"], "groom", "groom")
    barn.users.update_one({"id": "groom"}, {"$set": {"account_status": "closed"}})   # checked again at the write
    _resolve(client, conflict)
    written = barn.medication_logs.find_one({"written_from_sync_conflict_id": {"$exists": True}})
    assert written["completed_by"] == "groom" and "giver_check" not in written


def test_the_check_reads_the_pool_as_it_stands_when_the_dose_is_recorded(client, barn):
    order = _order(client, givers=["groom", "coach"]).json()
    barn.horses.update_one({"id": "h_adult"}, {"$set": {"removed_custodian_user_ids": ["coach"]}})
    found = _run(barn, lambda db: asyncio.gather(givers.check_at_recording(db, order, "groom"),
                                                 givers.check_at_recording(db, order, "coach")))
    assert list(found) == [givers.NAMED, None]
