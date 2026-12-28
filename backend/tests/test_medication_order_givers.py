"""C54 and C56 (3 Nov 2026), with Q16 "Record and hold" and Q17 "Your list" (27 Dec 2026).

An order names who may give it, from the people who may give the horse's doses, and nobody is named for the person.
Each dose is checked again as it is recorded: a named giver, or barn management, the horse's trainer or its owner side,
gives it; anyone else's dose is recorded as given all the same and held for barn management to review, never refused.
Behind CARE_ORDER_GIVERS_ENABLED (core/medication_givers). Real app and MongoDB."""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
import uuid
from datetime import datetime, timezone

import pytest

from core import horse_ledger_grants as hlg
from core import leasee_grants
from core import medication_givers as givers
from core import medication_orders as orders
from test_c103_minor_owner_writes import BARN, _headers, _person, _seed

ORDER = {"name": "Bute", "dosage": "1 g", "frequency": "daily"}
REFUSED = {"code": givers.NOT_LISTED_CODE, "message": givers.NOT_A_GIVER}


@pytest.fixture
def barn(client, isolated_app_database, monkeypatch):   # after the client, which clears the database
    monkeypatch.setenv(givers.GIVERS_ENV, "1")
    db = isolated_app_database
    _seed(db, client)   # manager (barn_manager), adult owns h_adult, the minor owns h_minor with a verified guardian
    db.users.insert_many([
        _person("groom", "groom", minor_status="adult"), _person("coach", "trainer", minor_status="adult"),
        _person("other_trainer", "trainer", minor_status="adult"),
        _person("student", "working_student", minor_status="adult"),
        _person("removed_manager", "barn_manager", minor_status="adult"),
        _person("closed_groom", "groom", minor_status="adult", account_status="closed"),
        _person("suspended_groom", "groom", minor_status="adult", role_status="suspended"),
        _person("elsewhere_manager", "barn_manager", minor_status="adult", barn_id="barn_c103_b"),
        _person("vet", "veterinarian", minor_status="adult", barn_id=None),
        _person("rider_a", "rider", minor_status="adult"), _person("lessee", "horse_owner", minor_status="adult")])
    db.horses.update_one({"id": "h_adult"},
                         {"$set": {"trainer_id": "coach", "removed_custodian_user_ids": ["removed_manager"]}})
    return db


def _order(client, horse="h_adult", uid="manager", role="barn_manager", **extra):
    return client.post("/api/medications", headers=_headers(uid, role), json={"horse_id": horse, **ORDER, **extra})


def _dose(client, order_id, uid, role, **extra):
    body = {"medication_id": order_id, "scheduled_time": "2026-12-20T08:00:00+00:00", "status": "given", **extra}
    return client.post("/api/medication-logs", headers=_headers(uid, role), json=body)


def _queued():
    return {"client_write_id": f"cw-{uuid.uuid4().hex}", "queued_at": datetime.now(timezone.utc).isoformat()}


def _run(db, coroutine_for):
    from motor.motor_asyncio import AsyncIOMotorClient

    async def go():
        mongo = AsyncIOMotorClient(os.environ["MONGO_URL"])
        try:
            return await coroutine_for(mongo[db.name])
        finally:
            mongo.close()
    return asyncio.run(go())


class _Missing:
    """What a read gives for a field, an item or a body that isn't there: false, holding nothing, and unequal to every
    value, another _Missing included. Asserts read through _at, so a change that stops writing a field fails the
    assert's own comparison, never raising before it compares."""

    def __init__(self, path):
        self.path = path

    def __eq__(self, other):
        return False

    def __ne__(self, other):
        return True

    __hash__ = object.__hash__

    def __bool__(self):
        return False

    def __contains__(self, item):
        return False

    def __repr__(self):
        return "<missing %s>" % "/".join(map(str, self.path))


def _at(value, *path):
    """``value[path[0]][path[1]]...``, a response read as its JSON body; anything not there is a new _Missing."""
    if hasattr(value, "status_code"):
        try:
            value = value.json()
        except ValueError:
            return _Missing(("body",) + path)
    for key in path:
        try:
            value = value[key]
        except (KeyError, IndexError, TypeError):
            return _Missing(path)
    return value


def _rows(value, *path):
    """The list at ``path``, to filter before an assert compares what is left: no list there leaves none."""
    items = _at(value, *path)
    return items if isinstance(items, list) else []


def _pick(value, path, *fields):
    """Each item's fields from the list at ``path``: one field gives its values, more give tuples; no list, missing."""
    items = _at(value, *path)
    if not isinstance(items, list):
        return _Missing(path or ("list",))
    if len(fields) == 1:
        return [_at(item, fields[0]) for item in items]
    return [tuple(_at(item, field) for field in fields) for item in items]


def _id(response):
    """The id a write answered with. None fails here, as an assert, before a URL or a query uses it."""
    found = _at(response, "id")
    assert isinstance(found, str), response.text
    return found


def _made(response):
    """An order a test sets up: refused, or answered without its id, fails here as an assert."""
    assert response.status_code == 200, response.text
    _id(response)
    return response.json()


def _stored(collection, response):
    """The record a write answered with. Not stored fails here, as an assert."""
    found = collection.find_one({"id": _id(response)})
    assert found is not None, response.text
    return found


def _log(db, response):
    assert response.status_code == 200, response.text
    return _stored(db.medication_logs, response)


def _written(db):
    """The dose written when barn management resolved the sync conflict."""
    written = db.medication_logs.find_one({"written_from_sync_conflict_id": {"$exists": True}})
    assert written is not None, "no dose was written on resolve"
    return written


def _server_errors_answered(client, monkeypatch):
    """Answer an error inside the app as a 500, as a deployed server does, so the test's assert on the status fails
    rather than the error raising through the client. Starlette's TestClient reads this switch from its transport."""
    monkeypatch.setattr(client._transport, "raise_server_exceptions", False)


# --- the field --------------------------------------------------------------------------------------------------------

def test_an_order_names_who_may_give_it(client, barn):
    made = _order(client, givers=["groom", "coach", "adult", "groom"])
    assert made.status_code == 200, made.text
    assert _at(made, "givers") == ["adult", "coach", "groom"]   # each once, in a stable order
    assert _at(_stored(barn.medications, made), "givers") == ["adult", "coach", "groom"]


@pytest.mark.parametrize("sent", [{}, {"givers": None}, {"givers": []}])
def test_nobody_is_named_for_the_person(client, barn, sent):
    made = _order(client, **sent)
    assert made.status_code == 200, made.text
    assert "givers" not in _stored(barn.medications, made)


def test_with_the_switch_off_givers_are_ignored(client, barn, monkeypatch):
    monkeypatch.delenv(givers.GIVERS_ENV)
    made = _order(client, givers=["groom", "nobody_at_all"])
    assert made.status_code == 200, made.text
    assert "givers" not in _stored(barn.medications, made)


def _guardian_link(db, **change):
    db.guardian_links.update_many({"guardian_user_id": "guardian"}, {"$set": change})


@pytest.mark.parametrize("horse,uid,link", [
    ("h_adult", "stranger", None),            # a parent with no tie to the horse
    ("h_adult", "elsewhere_manager", None),   # management of another barn
    ("h_adult", "removed_manager", None),     # someone the owner removed from the horse
    ("h_adult", "closed_groom", None),        # a closed account
    ("h_adult", "suspended_groom", None),     # suspended at the barn
    ("h_adult", "nobody_at_all", None),       # no such person
    ("h_minor", "minor", None),               # a minor owner: their guardian is the owner side (C55)
    ("h_minor", "guardian", {"disputed": True}),   # a guardian whose link no longer stands, though it still says active
    ("h_minor", "guardian", {"expires_at": "2026-01-01T00:00:00+00:00"}),
])
def test_someone_who_may_not_give_its_doses_is_refused(client, barn, horse, uid, link):
    if link:
        _guardian_link(barn, **link)
    refused = _order(client, horse, givers=["groom", uid])
    assert (refused.status_code, _at(refused, "detail")) == (422, REFUSED)
    assert barn.medications.count_documents({}) == 0


@pytest.mark.parametrize("horse,uid", [("h_adult", "adult"), ("h_minor", "guardian"), ("h_adult", "manager"),
                                       ("h_adult", "student"), ("h_adult", "coach"), ("h_adult", "other_trainer")])
def test_the_owner_side_management_staff_and_the_trainer_may_be_named(client, barn, horse, uid):
    made = _order(client, horse, givers=[uid])
    assert made.status_code == 200, made.text
    assert _at(made, "givers") == [uid]


@pytest.mark.parametrize("value", ["groom", [1], [""], [" groom"], {"id": "groom"},
                                   [f"g{i}" for i in range(givers.MAX_GIVERS + 1)]])
def test_givers_of_another_shape_are_refused(client, barn, value):
    refused = _order(client, givers=value)
    assert (refused.status_code, _at(refused, "detail")) == (422, givers.GIVERS_INVALID)
    assert barn.medications.count_documents({}) == 0


def test_the_form_offers_the_pool_with_nobody_chosen(client, barn, monkeypatch):
    monkeypatch.setenv(orders.QUICK_ENTRY_ENV, "1")
    answer = client.get("/api/care/order-entry", params={"horse_id": "h_adult"},
                        headers=_headers("manager", "barn_manager"))
    assert answer.status_code == 200, answer.text
    offered = {_at(p, "id"): p for p in _rows(answer, "givers")}
    assert set(offered) == {"adult", "coach", "groom", "manager", "other_trainer", "student"}
    assert set(_at(offered, "groom") or ()) == {"id", "name", "role"}   # who they are, and nothing ticked
    assert _at(offered, "groom", "name") == "groom" and _at(offered, "manager", "role")
    monkeypatch.delenv(givers.GIVERS_ENV)
    off = client.get("/api/care/order-entry", params={"horse_id": "h_adult"},
                     headers=_headers("manager", "barn_manager"))
    assert off.status_code == 200 and "givers" not in off.json()


def test_a_retry_naming_other_givers_is_another_order(client, barn, monkeypatch):
    monkeypatch.setenv(orders.OPERATIONS_ENV, "1")
    request = uuid.uuid4().hex
    first = _order(client, givers=["groom"], request_id=request)
    assert first.status_code == 200, first.text
    again = _order(client, givers=["groom"], request_id=request)
    assert (again.status_code, _at(again, "id")) == (200, _id(first))
    other = _order(client, givers=["coach"], request_id=request)
    assert other.status_code == 409 and _at(other, "detail", "code") == orders.REQUEST_REUSED_CODE
    assert barn.medications.count_documents({}) == 1


def test_an_order_naming_no_one_keeps_its_v1_fingerprint():
    order = {"horse_id": "h", **ORDER, "route": None, "times": []}
    words = {k: order.get(k) for k in orders.FINGERPRINT_FIELDS}
    v1 = hashlib.sha256(json.dumps(["medication-order-request:v1", words],
                                   sort_keys=True, separators=(",", ":"), default=str).encode()).hexdigest()
    assert orders._fingerprint(order) == orders._fingerprint({**order, "givers": None}) == v1   # a request from before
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

def test_a_dose_by_a_named_giver_is_not_held(client, barn):
    order = _made(_order(client, givers=["groom"]))
    row = _log(barn, _dose(client, order["id"], "groom", "groom"))
    assert _at(row, "giver_check") == givers.NAMED and "giver_hold" not in row
    assert barn.notifications.count_documents({"event_type": givers.NOTICE_EVENT}) == 0


@pytest.mark.parametrize("named", [None, ["groom"]])   # the order's names come on top of C56's list
@pytest.mark.parametrize("uid,role", [("manager", "barn_manager"), ("coach", "trainer")])
def test_management_and_the_horses_trainer_give_any_order(client, barn, named, uid, role):
    order = _made(_order(client, **({"givers": named} if named else {})))
    row = _log(barn, _dose(client, order["id"], uid, role))
    assert _at(row, "giver_check") == givers.BY_ROLE and "giver_hold" not in row


def test_the_owner_side_gives_any_order_and_a_minor_owner_does_not(client, barn):
    """Only barn staff record on /medication-logs, so the owner side is judged by the check itself."""
    adult, minor = _made(_order(client)), _made(_order(client, "h_minor"))
    found = _run(barn, lambda db: asyncio.gather(givers.check_at_recording(db, adult, "adult"),
                                                 givers.check_at_recording(db, minor, "guardian"),
                                                 givers.check_at_recording(db, minor, "minor")))
    assert list(found) == [givers.BY_ROLE, givers.BY_ROLE, givers.HELD]
    _guardian_link(barn, disputed=True)   # a guardian's link that no longer stands
    assert _run(barn, lambda db: givers.check_at_recording(db, minor, "guardian")) == givers.HELD


def _held_ok(client, barn, response, uid):
    """A held dose: answered as recorded, stored as given by ``uid``, held, and read back as given."""
    row = _log(barn, response)
    assert _at(response, "giver_check") == givers.HELD
    assert (_at(row, "completed_by"), _at(row, "status"), _at(row, "giver_check")) == (uid, "given", givers.HELD)
    assert _at(row, "giver_hold", "state") == givers.OPEN and _at(row, "giver_hold", "held_at")
    listed = client.get("/api/medication-logs", params={"medication_id": row["medication_id"]},
                        headers=_headers("manager", "barn_manager"))
    assert listed.status_code == 200, listed.text
    mine = [r for r in _rows(listed) if _at(r, "id") == row["id"]]
    assert [(_at(r, "status"), _at(r, "giver_check")) for r in mine] == [("given", givers.HELD)]   # once
    return row


@pytest.mark.parametrize("named,uid,role", [
    (None, "groom", "groom"),                    # staff, on an order naming no one: until staff can be marked (G-157)
    (None, "other_trainer", "trainer"),          # a trainer at the barn who doesn't train this horse
    (["coach"], "groom", "groom"),               # staff the order doesn't name
])
def test_a_dose_outside_the_orders_givers_is_recorded_and_held(client, barn, named, uid, role):
    order = _made(_order(client, **({"givers": named} if named else {})))
    _held_ok(client, barn, _dose(client, order["id"], uid, role), uid)


def test_a_held_dose_tells_barn_management_and_a_vet_with_a_grant(client, barn):
    barn[hlg.COLLECTION].insert_one({
        "id": "g1", "horse_id": "h_adult", "grant_type": hlg.GRANT_TYPE, "category": hlg.CATEGORY_PROVIDER,
        "status": hlg.STATUS_ACTIVE, "grantee_user_id": "vet", "barn_id": BARN})
    order = _made(_order(client))
    row = _held_ok(client, barn, _dose(client, order["id"], "groom", "groom"), "groom")
    told = {_at(n, "user_id"): n for n in barn.notifications.find({"event_type": givers.NOTICE_EVENT})}
    assert set(told) == {"manager", "vet"}   # not the groom, who recorded it, nor staff or the owner
    assert _at(told, "manager", "title") == "Dose held for review: Bute for Adult's"
    assert _at(told, "manager", "summary") == ("groom recorded this dose but isn't one of the people who may give "
                                               "it, so barn management will review it.")
    assert _at(told, "manager", "event_id") == row["id"]


def test_with_the_switch_off_no_dose_is_checked(client, barn, monkeypatch):
    order = _made(_order(client, givers=["groom"]))
    monkeypatch.delenv(givers.GIVERS_ENV)
    for uid, role, slot in (("groom", "groom", "2026-12-21"), ("student", "working_student", "2026-12-22")):
        row = _log(barn, _dose(client, order["id"], uid, role, scheduled_time=f"{slot}T08:00:00+00:00"))
        assert "giver_check" not in row and "giver_hold" not in row


def test_a_queued_dose_replayed_by_a_named_giver_is_not_held(client, barn):
    order = _made(_order(client, givers=["groom"]))
    row = _log(barn, _dose(client, order["id"], "groom", "groom", **_queued()))
    assert _at(row, "giver_check") == givers.NAMED


def test_a_queued_dose_whose_giver_no_longer_qualifies_when_it_syncs_is_held_not_refused(client, barn):
    """Suspended at the barn after naming: still signed in and still barn staff, so the route takes the dose, but no
    longer someone who may give it. Recorded as theirs and held (Q16)."""
    order = _made(_order(client, givers=["groom"]))
    barn.users.update_one({"id": "groom"}, {"$set": {"role_status": "suspended"}})
    _held_ok(client, barn, _dose(client, order["id"], "groom", "groom", **_queued()), "groom")


# --- a dose queued before the person's access to the horse ended (FD-27 with Q16; both leads, 27 Dec 2026) ----------

REMOVED_AT = "2026-12-26T12:00:00+00:00"
BEFORE, AFTER = "2026-12-26T11:59:00+00:00", "2026-12-26T12:01:00+00:00"


def _removal(barn, effective_at=REMOVED_AT, status=hlg.REMOVAL_APPROVED, **extra):
    """The server's record of the owner removing removed_manager (on h_adult's fence) from h_adult."""
    barn[hlg.REMOVAL_COLLECTION].insert_one({
        "id": f"rm-{uuid.uuid4().hex}", "barn_id": BARN, "horse_id": "h_adult", "target_user_id": "removed_manager",
        "target_role": "barn_manager", "status": status, **({"effective_at": effective_at} if effective_at else {}),
        **extra})


def _vet_grant(barn):
    barn[hlg.COLLECTION].insert_one({
        "id": "g1", "horse_id": "h_adult", "grant_type": hlg.GRANT_TYPE, "category": hlg.CATEGORY_PROVIDER,
        "status": hlg.STATUS_ACTIVE, "grantee_user_id": "vet", "barn_id": BARN})


def _from_removed(client, order_id, **sent):
    return _dose(client, order_id, "removed_manager", "barn_manager", **sent)


@pytest.mark.parametrize("status,earlier", [
    (hlg.REMOVAL_APPROVED, []),
    (hlg.REMOVAL_APPROVING, []),   # claimed and in effect, not yet finished
    (hlg.REMOVAL_APPROVED, [{"status": hlg.REMOVAL_CANCELLED, "effective_at": None,
                             "cancelled_at": "2026-12-25T09:00:00+00:00"}]),   # an earlier request, never in effect
    # The removal in effect decides: removed at 11:00 and put back at 11:30, then removed again at 12:00.
    (hlg.REMOVAL_APPROVED, [{"effective_at": "2026-12-26T11:00:00+00:00", "status": hlg.REMOVAL_UNDONE,
                             "undone_at": "2026-12-26T11:30:00+00:00"}]),
    # An older removal left approved when they came to own the horse, then a new one at 12:00: the newer decides.
    (hlg.REMOVAL_APPROVED, [{"effective_at": "2026-12-26T11:00:00+00:00"}]),
], ids=["approved", "approving", "cancelled_request_before", "earlier_removal_undone", "re_removed"])
def test_a_dose_queued_before_the_persons_access_to_the_horse_ended_is_recorded_and_held(client, barn, status, earlier):
    _vet_grant(barn)
    order = _made(_order(client))
    for change in earlier:
        _removal(barn, **change)
    _removal(barn, status=status)
    answer = _from_removed(client, order["id"], client_write_id="cw-before-removal", queued_at=BEFORE,
                           notes="Given at the gate")
    assert answer.status_code == 200, answer.text
    row = _log(barn, answer)
    assert (_at(row, "completed_by"), _at(row, "status"), _at(row, "giver_check"),
            _at(row, "giver_hold", "state")) == ("removed_manager", "given", givers.HELD, givers.OPEN)
    # Their own receipt only, as the incident route gives one: what they sent, its id, who recorded it and when.
    assert answer.json() == {
        "medication_id": order["id"], "scheduled_time": "2026-12-20T08:00:00+00:00", "status": "given",
        "notes": "Given at the gate", "client_log_id": "cw-before-removal", "client_write_id": "cw-before-removal",
        "queued_at": BEFORE, "id": row["id"], "completed_by": "removed_manager",
        "completed_at": _at(row, "completed_at")}
    told = {_at(n, "user_id") for n in barn.notifications.find({"event_type": givers.NOTICE_EVENT,
                                                               "event_id": row["id"]})}
    assert told == {"manager", "vet"}   # never the person removed, though they manage the barn
    manager, removed = _headers("manager", "barn_manager"), _headers("removed_manager", "barn_manager")
    assert _pick(client.get("/api/care/giver-holds", headers=manager), ("items",), "id") == [row["id"]]
    assert _at(client.get("/api/care/giver-holds", headers=removed), "items") == []
    assert client.post(f"/api/care/giver-holds/{row['id']}/review", headers=removed).status_code == 404
    listed = client.get("/api/medication-logs", params={"medication_id": order["id"]}, headers=manager)
    assert _pick(listed, (), "id", "status") == [(row["id"], "given")]   # it counts as given
    fenced = client.get("/api/medication-logs", params={"medication_id": order["id"]}, headers=removed)
    assert row["id"] not in fenced.text   # their reads of the horse stay fenced


@pytest.mark.parametrize("sent,removals", [
    ({"client_write_id": "cw-late", "queued_at": AFTER}, [{}]),        # queued after the access ended
    ({}, [{}]),                                                          # sent live, after it ended
    ({"queued_at": BEFORE}, [{}]),                                       # a time, but not a queued write
    ({"client_write_id": "cw-odd", "queued_at": "not a time"}, [{}]),
    ({"client_write_id": "cw-local", "queued_at": "2026-12-26T11:59:00"}, [{}]),   # a queued time with no zone
    ({"client_write_id": "cw-none", "queued_at": BEFORE}, []),          # no removal on record
    ({"client_write_id": "cw-untimed", "queued_at": BEFORE}, [{"effective_at": None}, {}]),   # one has no time
    ({"client_write_id": "cw-pending", "queued_at": BEFORE}, [{"status": hlg.REMOVAL_PENDING, "effective_at": None}]),
    ({"client_write_id": "cw-bad-status", "queued_at": BEFORE, "status": "nonsense"}, [{}]),   # never a 422
    ({"client_write_id": "cw-void", "queued_at": BEFORE, "status": "voided"}, [{}]),   # a void records no care given
    ({"client_write_id": "cw-missed", "queued_at": BEFORE, "status": "missed"}, [{}]),   # Q16 protects doses given
    ({"client_write_id": "cw-skipped", "queued_at": BEFORE, "status": "skipped"}, [{}]),
    ({"client_write_id": "cw-scheduled", "queued_at": BEFORE, "status": "scheduled"}, [{}]),
    # Queued more than an hour before the dose's time (C65's window): not that dose, whatever the device says.
    ({"client_write_id": "cw-early", "queued_at": BEFORE, "scheduled_time": "2026-12-26T13:00:00+00:00"}, [{}]),
    ({"client_write_id": "cw-forged", "queued_at": "2025-12-26T11:59:00+00:00"}, [{}]),
    ({"client_write_id": "cw-no-zone", "queued_at": BEFORE, "scheduled_time": "2026-12-20T08:00:00"}, [{}]),
    # The removal that fenced them is undone; an older one left approved fences them now, from 11:00.
    ({"client_write_id": "cw-undone-newer", "queued_at": BEFORE},
     [{"effective_at": "2026-12-26T11:00:00+00:00"},
      {"status": hlg.REMOVAL_UNDONE, "undone_at": "2026-12-26T12:30:00+00:00"}]),
], ids=["queued_after", "live", "time_not_queued", "unreadable_time", "queued_without_zone", "no_removal",
        "untimed_removal", "pending_only", "bad_status", "voided", "missed", "skipped", "scheduled",
        "outside_the_window", "forged_old_time", "due_without_zone", "newer_removal_undone"])
def test_anything_else_from_the_removed_person_meets_the_fence_with_nothing_stored(client, barn, sent, removals):
    order = _made(_order(client))
    for change in removals:
        _removal(barn, **change)
    refused = _from_removed(client, order["id"], **sent)
    assert (refused.status_code, _at(refused, "detail")) == (404, "Medication not found")
    assert barn.medication_logs.count_documents({"medication_id": order["id"]}) == 0
    assert barn.notifications.count_documents({"event_type": givers.NOTICE_EVENT}) == 0


def test_a_completed_dose_is_held_as_a_dose_given(client, barn):
    order = _made(_order(client))
    _removal(barn)
    answer = _from_removed(client, order["id"], client_write_id="cw-completed", queued_at=BEFORE, status="completed")
    assert answer.status_code == 200, answer.text
    assert _at(answer, "status") == "completed" and "giver_check" not in answer.json()
    row = _log(barn, answer)
    assert (_at(row, "completed_by"), _at(row, "status"), _at(row, "giver_check")) == \
        ("removed_manager", "completed", givers.HELD)


@pytest.mark.parametrize("due", [
    "2026-12-26T12:30:00+00:00",   # given early, for a time after the access ended: never lost to a second dose
    "2026-12-26T12:59:00+00:00",   # its window opened exactly when it was queued (an hour before its time)
], ids=["early_dose", "window_opens_at_the_queued_time"])
def test_an_early_dose_queued_inside_its_window_is_held(client, barn, due):
    order = _made(_order(client))
    _removal(barn)
    answer = _from_removed(client, order["id"], client_write_id="cw-early-ok", queued_at=BEFORE, scheduled_time=due)
    assert answer.status_code == 200, answer.text
    assert _at(_log(barn, answer), "giver_check") == givers.HELD


def test_a_dose_time_long_past_is_judged_as_a_late_dose(client, barn):
    order = _made(_order(client))
    _removal(barn)
    answer = _from_removed(client, order["id"], client_write_id="cw-year-one", queued_at=BEFORE,
                           scheduled_time="0001-01-01T00:00:00+00:00")   # no date is too early to judge by
    assert answer.status_code == 200, answer.text
    assert _at(_log(barn, answer), "giver_check") == givers.HELD


def _fenced(response):
    assert (response.status_code, _at(response, "detail")) == (404, "Medication not found")


def test_the_removed_person_sending_someone_elses_key_meets_the_fence(client, barn):
    order = _made(_order(client))
    theirs = _log(barn, _dose(client, order["id"], "groom", "groom", client_write_id="cw-shared", queued_at=BEFORE))
    _removal(barn)
    refused = _from_removed(client, order["id"], client_write_id="cw-shared", queued_at=BEFORE)
    _fenced(refused)
    assert theirs["id"] not in refused.text
    assert barn.medication_logs.count_documents({"medication_id": order["id"]}) == 1


def test_a_send_already_held_for_staff_meets_the_fence_and_stores_nothing(client, barn):
    order = _made(_order(client))
    barn.horses.update_one({"id": "h_adult"}, {"$set": {"removed_custodian_user_ids": []}})   # before the removal
    assert _dose(client, order["id"], "manager", "barn_manager", **_queued()).status_code == 200   # takes the slot
    held = _from_removed(client, order["id"], client_write_id="cw-held", queued_at=BEFORE)
    assert held.status_code == 202, held.text   # held behind it for staff, as any queued second dose
    barn.horses.update_one({"id": "h_adult"}, {"$set": {"removed_custodian_user_ids": ["removed_manager"]}})
    _removal(barn)
    _fenced(_from_removed(client, order["id"], client_write_id="cw-held", queued_at=BEFORE))
    assert barn.medication_logs.count_documents({"medication_id": order["id"]}) == 1


def test_a_dose_for_a_slot_voided_since_meets_the_fence_and_stores_nothing(client, barn):
    order = _made(_order(client))
    given = _log(barn, _dose(client, order["id"], "manager", "barn_manager"))
    voided = client.post(f"/api/medication-logs/{given['id']}/void", headers=_headers("manager", "barn_manager"),
                         json={"reason": "Entered on the wrong horse"})
    assert voided.status_code == 200, voided.text
    _removal(barn)
    _fenced(_from_removed(client, order["id"], client_write_id="cw-after-void", queued_at=BEFORE))
    assert barn.medication_logs.count_documents({"medication_id": order["id"]}) == 1


def test_a_dose_for_a_slot_another_dose_holds_is_recorded_with_the_overlap_noted(client, barn):
    order = _made(_order(client))
    other = _log(barn, _dose(client, order["id"], "manager", "barn_manager"))
    _removal(barn)
    answer = _from_removed(client, order["id"], client_write_id="cw-overlap", queued_at=BEFORE)
    assert answer.status_code == 200, answer.text
    row = _log(barn, answer)
    assert (_at(row, "giver_check"), _at(row, "schedule_conflict_state")) == (givers.HELD, "review_required")
    assert _pick(row, ("schedule_conflict_details", "overlaps"), "id") == [other["id"]]
    assert "occurrence_key" not in row and other["id"] not in answer.text   # the other dose stays the barn's
    assert barn.medication_logs.count_documents({"medication_id": order["id"]}) == 2


@pytest.mark.parametrize("status,caregiver", [
    ("given", "given"), ("given", "missed"), ("given", "skipped"),
    ("missed", "given"), ("skipped", "given"),   # from the removed person these store nothing: nothing to block
], ids=["given_then_given", "given_then_missed", "given_then_skipped", "missed_then_given", "skipped_then_given"])
@pytest.mark.parametrize("queued", [False, True], ids=["live", "queued"])
def test_a_dose_from_the_removed_person_never_blocks_the_caregivers_dose(client, barn, status, caregiver, queued):
    order = _made(_order(client))
    _removal(barn)
    first = _from_removed(client, order["id"], client_write_id=f"cw-{status}", queued_at=BEFORE, status=status)
    assert first.status_code == (200 if status == "given" else 404), first.text
    answer = _dose(client, order["id"], "manager", "barn_manager", status=caregiver, **(_queued() if queued else {}))
    assert answer.status_code == 200, answer.text   # never a review prompt, never held in sync conflicts
    row = _log(barn, answer)
    assert (_at(row, "status"), bool(_at(row, "occurrence_key"))) == (caregiver, True)   # it holds the slot
    if status == "given":
        assert "occurrence_key" not in _stored(barn.medication_logs, first)
        assert _at(row, "schedule_conflict_state") == "review_required"   # noted, as the held dose notes it
        assert _pick(row, ("schedule_conflict_details", "overlaps"), "id") == [_at(first, "id")]
    else:
        assert "schedule_conflict_state" not in row
    assert barn.medication_logs.count_documents({"medication_id": order["id"]}) == (2 if status == "given" else 1)


def test_a_voided_dose_from_the_removed_person_closes_no_slot(client, barn):
    order = _made(_order(client))
    _removal(barn)
    first = _from_removed(client, order["id"], client_write_id="cw-voided-held", queued_at=BEFORE)
    voided = client.post(f"/api/medication-logs/{_id(first)}/void", headers=_headers("manager", "barn_manager"),
                         json={"reason": "Wrong horse"})
    assert voided.status_code == 200, voided.text
    answer = _dose(client, order["id"], "manager", "barn_manager", **_queued())   # an offline dose syncing later
    assert answer.status_code == 200, answer.text


def test_a_voided_dose_held_from_one_removed_person_closes_no_slot_to_another(client, barn):
    order = _made(_order(client))
    _removal(barn)
    first = _from_removed(client, order["id"], client_write_id="cw-voided-one", queued_at=BEFORE)
    voided = client.post(f"/api/medication-logs/{_id(first)}/void", headers=_headers("manager", "barn_manager"),
                         json={"reason": "Wrong horse"})
    assert voided.status_code == 200, voided.text
    barn.horses.update_one({"id": "h_adult"}, {"$addToSet": {"removed_custodian_user_ids": "coach"}})
    _removal(barn, target_user_id="coach", target_role="trainer")   # h_adult's trainer, removed by the owner too
    other = _dose(client, order["id"], "coach", "trainer", client_write_id="cw-other-removed", queued_at=BEFORE)
    assert other.status_code == 200, other.text   # recorded and held: the void was someone else's
    assert _at(_log(barn, other), "giver_check") == givers.HELD
    again = _from_removed(client, order["id"], client_write_id="cw-voided-two", queued_at=BEFORE)
    _fenced(again)   # their own voided dose: never recorded again, as main refuses it


def test_a_voided_dose_of_theirs_still_closes_the_slot_once_their_access_is_back(client, barn):
    order = _made(_order(client))
    _removal(barn)
    first = _from_removed(client, order["id"], client_write_id="cw-voided-mine", queued_at=BEFORE)
    voided = client.post(f"/api/medication-logs/{_id(first)}/void", headers=_headers("manager", "barn_manager"),
                         json={"reason": "Wrong horse"})
    assert voided.status_code == 200, voided.text
    barn[hlg.REMOVAL_COLLECTION].update_many({"target_user_id": "removed_manager"}, {"$set": {
        "status": hlg.REMOVAL_UNDONE, "undone_at": "2026-12-26T13:00:00+00:00"}})   # the owner undoes the removal
    barn.horses.update_one({"id": "h_adult"}, {"$set": {"removed_custodian_user_ids": []}})
    again = _from_removed(client, order["id"], **_queued())
    assert again.status_code == 409 and _at(again, "detail", "code") == "medication_log_slot_voided", again.text


def test_an_accepted_overlap_notes_the_held_dose_too(client, barn):
    order = _made(_order(client))
    other = _log(barn, _dose(client, order["id"], "manager", "barn_manager"))
    _removal(barn)
    held = _from_removed(client, order["id"], client_write_id="cw-accepted", queued_at=BEFORE)
    answer = _dose(client, order["id"], "manager", "barn_manager", allow_schedule_conflict=True)
    assert answer.status_code == 200, answer.text
    row = _log(barn, answer)
    assert _at(row, "schedule_conflict_state") == "override_accepted"
    assert "noted" not in _at(row, "schedule_conflict_details") and _at(row, "schedule_conflict_details")
    assert _pick(row, ("schedule_conflict_details", "overlaps"), "id") == [other["id"], _at(held, "id")]


def test_a_reviewed_dose_from_the_removed_person_still_never_blocks(client, barn):
    order = _made(_order(client))
    _removal(barn)
    first = _from_removed(client, order["id"], client_write_id="cw-reviewed", queued_at=BEFORE)
    manager = _headers("manager", "barn_manager")
    assert client.post(f"/api/care/giver-holds/{_id(first)}/review", headers=manager).status_code == 200
    answer = _dose(client, order["id"], "manager", "barn_manager")
    assert answer.status_code == 200, answer.text


def test_a_dose_from_the_removed_person_moved_to_another_time_still_holds_no_slot(client, barn):
    order = _made(_order(client))
    _removal(barn)
    first = _from_removed(client, order["id"], client_write_id="cw-moved", queued_at=BEFORE)
    later = "2026-12-21T08:00:00+00:00"
    moved = client.patch(f"/api/medication-logs/{_id(first)}", headers=_headers("manager", "barn_manager"),
                         json={"scheduled_time": later, "reason": "Corrected after a check"})
    assert moved.status_code == 200, moved.text
    assert "occurrence_key" not in _stored(barn.medication_logs, first)
    answer = _dose(client, order["id"], "manager", "barn_manager", scheduled_time=later)
    assert answer.status_code == 200, answer.text


def test_a_second_dose_from_the_removed_person_for_the_slot_notes_the_first(client, barn):
    order = _made(_order(client))
    _removal(barn)
    first = _from_removed(client, order["id"], client_write_id="cw-one", queued_at=BEFORE)
    second = _from_removed(client, order["id"], client_write_id="cw-two", queued_at=BEFORE)
    assert (first.status_code, second.status_code) == (200, 200), second.text
    row = _log(barn, second)
    assert _pick(row, ("schedule_conflict_details", "overlaps"), "id") == [_at(first, "id")]


def test_a_replay_from_the_removed_person_tells_whoever_the_first_send_missed(client, barn):
    order = _made(_order(client))
    _removal(barn)
    sent = {"client_write_id": "cw-retold", "queued_at": BEFORE}
    assert _from_removed(client, order["id"], **sent).status_code == 200
    barn.notifications.delete_many({"event_type": givers.NOTICE_EVENT})   # as if the first send's notices were lost
    assert _from_removed(client, order["id"], **sent).status_code == 200
    assert [_at(n, "user_id") for n in barn.notifications.find({"event_type": givers.NOTICE_EVENT})] == ["manager"]


def test_with_the_switch_off_a_dose_queued_before_the_access_ended_meets_the_fence(client, barn, monkeypatch):
    order = _made(_order(client))
    _removal(barn)
    monkeypatch.delenv(givers.GIVERS_ENV)
    refused = _from_removed(client, order["id"], client_write_id="cw-off", queued_at=BEFORE)
    assert (refused.status_code, _at(refused, "detail")) == (404, "Medication not found")
    assert barn.medication_logs.count_documents({"medication_id": order["id"]}) == 0


def test_a_replay_from_the_removed_person_gives_the_same_receipt_and_stores_nothing_twice(client, barn):
    order = _made(_order(client))
    _removal(barn)
    sent = {"client_write_id": "cw-replayed", "queued_at": BEFORE, "notes": "Given at the gate"}
    first = _from_removed(client, order["id"], **sent)
    assert first.status_code == 200, first.text
    corrected = client.patch(f"/api/medication-logs/{_id(first)}", headers=_headers("manager", "barn_manager"),
                             json={"notes": "Given in the stall", "reason": "Corrected after a check"})
    assert corrected.status_code == 200, corrected.text
    again = _from_removed(client, order["id"], **sent)
    assert again.status_code == 200, again.text
    assert again.json() == {**first.json(), "duplicate": True}   # what they sent: never the correction
    assert barn.medication_logs.count_documents({"medication_id": order["id"]}) == 1
    assert [_at(n, "user_id") for n in barn.notifications.find({"event_type": givers.NOTICE_EVENT})] == ["manager"]


def _held(client, barn, order_id, uid, role):
    """A queued dose by ``uid`` held behind another dose of the same slot, as a sync conflict."""
    slot = "2026-12-20T08:00:00+00:00"
    first = _dose(client, order_id, "manager", "barn_manager", client_write_id=f"cw-{uuid.uuid4().hex}", queued_at=slot)
    assert first.status_code == 200, first.text
    held = _dose(client, order_id, uid, role, client_write_id=f"cw-{uuid.uuid4().hex}", queued_at=slot)
    assert held.status_code == 202, held.text
    conflict = _at(held, "sync_conflict_id")
    assert isinstance(conflict, str), held.text
    return conflict


def _resolve(client, conflict_id):
    resolved = client.post(f"/api/sync-conflicts/{conflict_id}/resolve", json={"decision": "both_distinct"},
                           headers=_headers("manager", "barn_manager"))
    assert resolved.status_code == 200, resolved.text


def test_a_held_queued_dose_written_on_resolve_is_checked_for_the_person_who_queued_it(client, barn):
    order = _made(_order(client, givers=["groom"]))
    _resolve(client, _held(client, barn, order["id"], "groom", "groom"))
    written = _written(barn)
    assert (_at(written, "completed_by"), _at(written, "giver_check")) == ("groom", givers.NAMED)
    assert "giver_hold" not in written


def test_a_named_giver_who_no_longer_qualifies_when_the_queued_dose_is_written_is_held(client, barn):
    order = _made(_order(client, givers=["groom"]))
    conflict = _held(client, barn, order["id"], "groom", "groom")
    barn.users.update_one({"id": "groom"}, {"$set": {"account_status": "closed"}})   # checked again at the write
    _resolve(client, conflict)   # never refused
    written = _written(barn)
    assert (_at(written, "completed_by"), _at(written, "giver_check")) == ("groom", givers.HELD)
    assert _at(written, "giver_hold", "state") == givers.OPEN
    assert barn.notifications.count_documents({"event_type": givers.NOTICE_EVENT, "event_id": written["id"]}) == 1


def test_the_check_reads_the_pool_as_it_stands_when_the_dose_is_recorded(client, barn):
    order = _made(_order(client, givers=["groom", "student"]))
    barn.horses.update_one({"id": "h_adult"}, {"$set": {"removed_custodian_user_ids": ["student"]}})
    found = _run(barn, lambda db: asyncio.gather(givers.check_at_recording(db, order, "groom"),
                                                 givers.check_at_recording(db, order, "student")))
    assert list(found) == [givers.NAMED, givers.HELD]


# --- barn management's review -----------------------------------------------------------------------------------------

def test_barn_management_reviews_a_held_dose(client, barn):
    order = _made(_order(client))
    row = _held_ok(client, barn, _dose(client, order["id"], "groom", "groom"), "groom")
    manager = _headers("manager", "barn_manager")
    listed = client.get("/api/care/giver-holds", headers=manager)
    assert listed.status_code == 200, listed.text
    assert _pick(listed, ("items",), "id", "horse_name", "medication_name", "recorded_by_name") == \
        [(row["id"], "Adult's", "Bute", "groom")]
    assert client.get("/api/care/giver-holds", headers=_headers("groom", "groom")).status_code == 403
    groom = _headers("groom", "groom")
    assert client.post(f"/api/care/giver-holds/{row['id']}/review", headers=groom).status_code == 403
    reviewed = client.post(f"/api/care/giver-holds/{row['id']}/review", headers=manager)
    assert reviewed.status_code == 200, reviewed.text
    hold = _at(barn.medication_logs.find_one({"id": row["id"]}), "giver_hold")
    assert (_at(hold, "state"), _at(hold, "reviewed_by")) == (givers.REVIEWED, "manager") and _at(hold, "reviewed_at")
    assert _at(barn.medication_logs.find_one({"id": row["id"]}), "status") == "given"   # the dose stands as recorded
    assert _at(client.get("/api/care/giver-holds", headers=manager), "items") == []
    again = client.post(f"/api/care/giver-holds/{row['id']}/review", headers=manager)
    assert again.status_code == 200 and _at(again, "giver_hold", "reviewed_at") == _at(hold, "reviewed_at")
    assert barn.audit_log.count_documents({"action": "medication_log.giver_hold_reviewed"}) == 1


def test_a_dose_that_was_never_held_has_no_review(client, barn):
    order = _made(_order(client, givers=["groom"]))
    row = _log(barn, _dose(client, order["id"], "groom", "groom"))
    missing = client.post(f"/api/care/giver-holds/{row['id']}/review", headers=_headers("manager", "barn_manager"))
    assert (missing.status_code, _at(missing, "detail")) == (404, "Medication log not found")


def test_with_the_switch_off_there_is_no_review(client, barn, monkeypatch):
    monkeypatch.delenv(givers.GIVERS_ENV)
    manager = _headers("manager", "barn_manager")
    assert (lambda r: (r.status_code, _at(r, "detail")))(
        client.get("/api/care/giver-holds", headers=manager)) == (404, "Not found")
    assert (lambda r: (r.status_code, _at(r, "detail")))(
        client.post("/api/care/giver-holds/ml_x/review", headers=manager)) == (404, "Not found")


def test_with_the_switch_off_a_held_doses_replay_tells_no_one(client, barn, monkeypatch):
    order = _made(_order(client))
    queued = _queued()
    _held_ok(client, barn, _dose(client, order["id"], "groom", "groom", **queued), "groom")
    barn.notifications.delete_many({"event_type": givers.NOTICE_EVENT})
    monkeypatch.delenv(givers.GIVERS_ENV)
    assert _dose(client, order["id"], "groom", "groom", **queued).status_code == 200
    assert barn.notifications.count_documents({"event_type": givers.NOTICE_EVENT}) == 0


def test_a_replay_tells_whoever_a_first_write_missed_and_no_one_twice(client, barn):
    order = _made(_order(client))
    queued = _queued()
    first = _held_ok(client, barn, _dose(client, order["id"], "groom", "groom", **queued), "groom")
    barn.notifications.delete_many({"event_type": givers.NOTICE_EVENT})
    for _ in range(2):
        again = _dose(client, order["id"], "groom", "groom", **queued)
        assert again.status_code == 200 and _at(again, "id") == first["id"]
    assert [_at(n, "user_id") for n in barn.notifications.find({"event_type": givers.NOTICE_EVENT})] == ["manager"]
    assert barn.medication_logs.count_documents({"medication_id": order["id"]}) == 1


def test_a_held_dose_is_recorded_even_when_its_notice_cannot_be_written(client, barn, monkeypatch):
    from core import in_app_notices

    async def broken(*_args, **_kwargs):
        raise RuntimeError("notice store down")
    monkeypatch.setattr(in_app_notices, "update_one", broken)
    _server_errors_answered(client, monkeypatch)   # an error that escapes fails the status assert
    order = _made(_order(client))
    _held_ok(client, barn, _dose(client, order["id"], "groom", "groom"), "groom")
    assert barn.notifications.count_documents({"event_type": givers.NOTICE_EVENT}) == 0


def test_a_held_dose_is_recorded_even_when_no_one_can_be_found_to_tell(client, barn, monkeypatch):
    from core import barn_members
    from core.barn_scope import BARN_MANAGEMENT_ROLES
    real = barn_members.member_ids

    async def broken(db, barn_id, roles):   # who manages the barn can't be read; the giver check's reads still work
        if set(roles) == set(BARN_MANAGEMENT_ROLES):
            raise RuntimeError("members unreadable")
        return await real(db, barn_id, roles)
    monkeypatch.setattr(barn_members, "member_ids", broken)
    _server_errors_answered(client, monkeypatch)   # an error that escapes fails the status assert
    order = _made(_order(client))
    _held_ok(client, barn, _dose(client, order["id"], "groom", "groom"), "groom")
    assert barn.notifications.count_documents({"event_type": givers.NOTICE_EVENT}) == 0


@pytest.mark.parametrize("uid", ["elsewhere_manager", "removed_manager"])
def test_management_elsewhere_or_removed_from_the_horse_cannot_see_or_review_its_hold(client, barn, uid):
    order = _made(_order(client))
    row = _held_ok(client, barn, _dose(client, order["id"], "groom", "groom"), "groom")
    them = _headers(uid, "barn_manager")
    listed = client.get("/api/care/giver-holds", headers=them)
    assert listed.status_code == 200 and _at(listed, "items") == []
    refused = client.post(f"/api/care/giver-holds/{row['id']}/review", headers=them)
    assert (refused.status_code, _at(refused, "detail")) == (404, "Medication log not found")
    assert _at(barn.medication_logs.find_one({"id": row["id"]}), "giver_hold", "state") == givers.OPEN


def test_a_voided_held_dose_leaves_the_review_list(client, barn):
    order = _made(_order(client))
    row = _held_ok(client, barn, _dose(client, order["id"], "groom", "groom"), "groom")
    manager = _headers("manager", "barn_manager")
    voided = client.post(f"/api/medication-logs/{row['id']}/void", headers=manager, json={"reason": "Wrong horse"})
    assert voided.status_code == 200, voided.text
    assert _at(client.get("/api/care/giver-holds", headers=manager), "items") == []
    late = client.post(f"/api/care/giver-holds/{row['id']}/review", headers=manager)
    assert (late.status_code, _at(late, "detail")) == (404, "Medication log not found")
    assert _at(barn.medication_logs.find_one({"id": row["id"]}), "giver_hold", "state") == givers.OPEN


def test_a_replay_of_a_voided_held_dose_tells_no_one(client, barn):
    order = _made(_order(client))
    queued = _queued()
    row = _held_ok(client, barn, _dose(client, order["id"], "groom", "groom", **queued), "groom")
    manager = _headers("manager", "barn_manager")
    assert client.post(f"/api/medication-logs/{row['id']}/void", headers=manager,
                       json={"reason": "Wrong horse"}).status_code == 200
    barn.notifications.delete_many({"event_type": givers.NOTICE_EVENT})
    assert _dose(client, order["id"], "groom", "groom", **queued).status_code == 200
    assert barn.notifications.count_documents({"event_type": givers.NOTICE_EVENT}) == 0


def test_readers_who_arent_barn_staff_see_the_dose_held_but_not_its_review(client, barn):
    order = _made(_order(client))
    row = _held_ok(client, barn, _dose(client, order["id"], "groom", "groom"), "groom")
    manager = _headers("manager", "barn_manager")
    assert client.post(f"/api/care/giver-holds/{row['id']}/review", headers=manager).status_code == 200
    barn.horses.update_one({"id": "h_adult"}, {"$set": {"rider_user_ids": ["rider_a"]}})
    params = {"medication_id": order["id"]}
    for uid, role in (("adult", "horse_owner"), ("rider_a", "rider")):   # the owner side; a rider of the horse
        rows = client.get("/api/medication-logs", headers=_headers(uid, role), params=params)
        assert rows.status_code == 200, rows.text
        mine = [r for r in _rows(rows) if _at(r, "id") == row["id"]]
        assert [(_at(r, "giver_check"), "giver_hold" in r) for r in mine] == [(givers.HELD, False)], rows.text
        assert "reviewed_by" not in rows.text
    barn.horses.update_one({"id": "h_adult"}, {"$set": {leasee_grants.HORSE_FIELD: ["lessee"]}})
    barn[leasee_grants.COLLECTION].insert_one({
        "id": "lease-1", "horse_id": "h_adult", "barn_id": BARN, "grant_type": leasee_grants.GRANT_TYPE,
        "grantee_user_id": "lessee", "status": leasee_grants.STATUS_ACTIVE})
    for uid in ("adult", "lessee"):   # the owner side; a lessee, who doesn't speak for the horse
        summary = client.get("/api/horse-ledger/h_adult/owner-summary", headers=_headers(uid, "horse_owner"))
        assert summary.status_code == 200, summary.text
        logs = _rows(summary, "visible_sections", "health", "medication_logs_30d")
        logged = [r for r in logs if _at(r, "id") == row["id"]]
        assert [(_at(r, "giver_check"), "giver_hold" in r) for r in logged] == [(givers.HELD, False)], summary.text
    staff = client.get("/api/medication-logs", headers=manager, params=params)
    assert [_at(r, "giver_hold", "reviewed_by") for r in _rows(staff) if _at(r, "id") == row["id"]] == ["manager"]


def test_a_held_dose_written_before_the_hold_was_reviewed_counts_once(client, barn):
    """Held is a mark on the one dose record: a second dose of the same slot meets it as any given dose."""
    order = _made(_order(client))
    _held_ok(client, barn, _dose(client, order["id"], "groom", "groom"), "groom")
    second = _dose(client, order["id"], "manager", "barn_manager")
    assert second.status_code == 409 and _at(second, "detail", "code") == "schedule_conflict_review_required"
    assert barn.medication_logs.count_documents({"medication_id": order["id"]}) == 1
