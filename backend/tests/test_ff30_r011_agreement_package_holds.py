"""FF-30-R011 PR B (#1701 item 8), switched behind COMMS_FEATURES=agreement_package_holds: a record hold also covers
the record's package.

With the switch on, a legal hold naming one record also holds:
- the audit rows about it (``audit_log`` with that ``resource_id``), whatever collection the hold names;
- for a document request (a hold naming ``document_requests``, or no collection), its guardian copies
  (``document_requests`` with ``guardian_envelope_of`` equal to it) and their audit rows (a copy's id is the
  request's id, ``-g-`` and a hash: core/guardian_envelopes.child_id).

``hold_for`` (one row) and ``hold_clauses`` (the same rule as a query) agree, which a real-Mongo test checks. It only
ever holds more. With the switch off nothing changes. RETENTION_JOB_APPLY stays off, so nothing is purged live
either way; document requests are in no purge pass, so today the switch keeps a held request's audit rows.
"""
from __future__ import annotations

import os
import uuid
from datetime import timedelta
from typing import Any, Dict, List

import pytest

from core import retention
from test_community_help import _capture_audit  # noqa: F401
from test_retention_job import NOW, SUPER, _run, _seeded, storage  # noqa: F401 -- the storage fixture

SWITCH = "agreement_package_holds"
REQUEST = "dr-1"
COPY = "dr-1-g-38e04f8a28d6"        # core/guardian_envelopes.child_id("dr-1", "u-g")
EIGHT_YEARS = (NOW - timedelta(days=8 * 365)).isoformat()


@pytest.fixture
def on(monkeypatch):
    monkeypatch.setenv("COMMS_FEATURES", SWITCH)
    monkeypatch.delenv("RETENTION_JOB_APPLY", raising=False)


@pytest.fixture
def off(monkeypatch):
    monkeypatch.setenv("COMMS_FEATURES", "retention_hold_trace")
    monkeypatch.delenv("RETENTION_JOB_APPLY", raising=False)


def _hold(**scope) -> Dict[str, Any]:
    full = {"collection": None, "record_id": None, "user_id": None, "barn_id": None, **scope}
    return {"id": f"h-{uuid.uuid4().hex[:6]}", "status": retention.HOLD_ACTIVE, "scope": full}


AUDIT_ROWS: List[Dict[str, Any]] = [
    {"id": "a-request", "resource_type": "document_request", "resource_id": REQUEST},
    {"id": "a-request-other-type", "resource_type": "docusign_envelope", "resource_id": REQUEST},
    {"id": "a-copy", "resource_type": "document_request", "resource_id": COPY},
    {"id": "a-bare-prefix", "resource_type": "document_request", "resource_id": "dr-1-g-"},
    {"id": "a-not-a-copy", "resource_type": "document_request", "resource_id": "dr-1-gx"},
    {"id": "a-short", "resource_type": "document_request", "resource_id": "dr-1-g"},
    {"id": "a-next", "resource_type": "document_request", "resource_id": "dr-1-g."},
    {"id": "a-longer-id", "resource_type": "document_request", "resource_id": "dr-10"},
    {"id": "a-other-request", "resource_type": "document_request", "resource_id": "dr-2"},
    {"id": "a-other-copy", "resource_type": "document_request", "resource_id": "dr-2-g-38e04f8a28d6"},
    {"id": "a-none", "action": "login"},
    {"id": REQUEST, "action": "an audit row whose own id is the held id"},
]
REQUEST_ROWS: List[Dict[str, Any]] = [
    {"id": REQUEST},
    {"id": COPY, "guardian_envelope_of": REQUEST},
    {"id": "dr-1-g-second", "guardian_envelope_of": REQUEST},
    {"id": "dr-2-g-38e04f8a28d6", "guardian_envelope_of": "dr-2"},
    {"id": "dr-1-g-not-linked"},          # an id that looks like a copy is not one without the link
    {"id": "dr-2"},
]
HOLDS = {
    "request": _hold(collection="document_requests", record_id=REQUEST),
    "any-collection": _hold(record_id=REQUEST),
    "other-collection": _hold(collection="health_documents", record_id=REQUEST),
    "audit-collection": _hold(collection="audit_log", record_id=REQUEST),
    "copy": _hold(collection="document_requests", record_id=COPY),
    "lifted": {**_hold(collection="document_requests", record_id=REQUEST), "status": retention.HOLD_LIFTED},
    "person": _hold(user_id="u-1"),
    "barn": _hold(barn_id="barn-1"),
}


def _held(rows, collection, hold) -> set:
    return {row["id"] for row in rows if retention.hold_for(row, collection, [hold])}


PACKAGE_AUDIT = {"a-request", "a-request-other-type", "a-copy", "a-bare-prefix"}
PACKAGE_COPIES = {COPY, "dr-1-g-second"}


def test_switched_on_a_request_hold_keeps_its_audit_rows_its_guardian_copies_and_their_audit_rows(on):
    for name in ("request", "any-collection"):
        hold = HOLDS[name]
        own = {REQUEST} if name == "any-collection" else set()     # a hold naming no collection holds the id anywhere
        assert _held(AUDIT_ROWS, "audit_log", hold) == PACKAGE_AUDIT | own, name
        assert _held(REQUEST_ROWS, "document_requests", hold) == {REQUEST} | PACKAGE_COPIES, name


def test_switched_on_a_hold_on_another_collection_keeps_the_records_audit_rows_only(on):
    assert _held(AUDIT_ROWS, "audit_log", HOLDS["other-collection"]) == {"a-request", "a-request-other-type"}
    assert _held(REQUEST_ROWS, "document_requests", HOLDS["other-collection"]) == set()
    # A hold naming audit_log: that audit row, and the audit rows about the same id.
    assert _held(AUDIT_ROWS, "audit_log", HOLDS["audit-collection"]) == {REQUEST, "a-request", "a-request-other-type"}


def test_switched_on_a_hold_on_a_guardian_copy_keeps_that_copy_and_its_audit_rows_not_the_request(on):
    assert _held(AUDIT_ROWS, "audit_log", HOLDS["copy"]) == {"a-copy"}
    assert _held(REQUEST_ROWS, "document_requests", HOLDS["copy"]) == {COPY}


def test_switched_off_a_record_hold_keeps_only_its_own_row(off):
    assert _held(AUDIT_ROWS, "audit_log", HOLDS["request"]) == set()
    assert _held(REQUEST_ROWS, "document_requests", HOLDS["request"]) == {REQUEST}
    assert _held(AUDIT_ROWS, "audit_log", HOLDS["any-collection"]) == {REQUEST}
    assert retention.hold_clauses("audit_log", [HOLDS["request"]]) == []
    assert retention.hold_clauses("document_requests", [HOLDS["request"]]) == [{"id": REQUEST}]


def test_a_lifted_hold_keeps_no_package(on):
    assert _held(AUDIT_ROWS, "audit_log", HOLDS["lifted"]) == set()
    assert _held(REQUEST_ROWS, "document_requests", HOLDS["lifted"]) == set()
    assert retention.hold_clauses("audit_log", [HOLDS["lifted"]]) == []


@pytest.mark.parametrize("switch", ["on", "off"])
def test_it_only_ever_holds_more_and_leaves_other_holds_and_collections_alone(switch, monkeypatch):
    monkeypatch.setenv("COMMS_FEATURES", "")
    before = {(name, collection): _held(rows, collection, hold) for name, hold in HOLDS.items()
              for collection, rows in (("audit_log", AUDIT_ROWS), ("document_requests", REQUEST_ROWS),
                                       ("health_documents", REQUEST_ROWS + AUDIT_ROWS))}
    clauses_before = {(name, collection): retention.hold_clauses(collection, [hold]) for name, hold in HOLDS.items()
                      for collection in ("users", "health_documents", "notifications")}
    monkeypatch.setenv("COMMS_FEATURES", SWITCH if switch == "on" else "")
    for (name, collection), held in before.items():
        rows = AUDIT_ROWS if collection == "audit_log" else REQUEST_ROWS if collection == "document_requests" \
            else REQUEST_ROWS + AUDIT_ROWS
        now = _held(rows, collection, HOLDS[name])
        assert held <= now, (name, collection)
        if collection == "health_documents" or name in ("person", "barn", "lifted"):
            assert now == held, (name, collection)
    for (name, collection), clauses in clauses_before.items():
        assert retention.hold_clauses(collection, [HOLDS[name]]) == clauses, (name, collection)


@pytest.mark.parametrize("switch", ["on", "off"])
def test_hold_for_and_hold_clauses_agree_in_mongo(switch, monkeypatch, mongo_client):
    """hold_clauses is hold_for written as a query: the rows Mongo returns for a hold's clauses are exactly the rows
    hold_for holds, for every hold here, in both collections."""
    monkeypatch.setenv("COMMS_FEATURES", SWITCH if switch == "on" else "")
    database = mongo_client[os.environ["DB_NAME"]]
    for collection, rows in (("audit_log", AUDIT_ROWS), ("document_requests", REQUEST_ROWS)):
        scratch = database[f"r011b_{collection}_{uuid.uuid4().hex[:8]}"]
        try:
            scratch.insert_many([dict(row) for row in rows])
            for name, hold in HOLDS.items():
                clauses = retention.hold_clauses(collection, [hold])
                found = {row["id"] for row in scratch.find({"$or": clauses}, {"_id": 0, "id": 1})} if clauses else set()
                assert found == _held(rows, collection, hold), (switch, collection, name)
        finally:
            scratch.drop()


def test_the_copy_link_and_id_are_guardian_envelopes_own():
    from core import guardian_envelopes
    assert guardian_envelopes.PARENT_FIELD == retention._GUARDIAN_COPY_FIELD
    assert guardian_envelopes.child_id(REQUEST, "u-g") == COPY
    assert COPY.startswith(REQUEST + retention._GUARDIAN_COPY_ID)


def _world_with_a_package():
    db = _seeded()
    db.audit_log.rows.extend([
        {"id": "al-sent", "ts": EIGHT_YEARS, "action": "docusign.sent", "resource_type": "document_request",
         "resource_id": REQUEST, "actor_user_id": "u-sender"},
        {"id": "al-copy", "ts": EIGHT_YEARS, "action": "docusign.status", "resource_type": "document_request",
         "resource_id": COPY},
        {"id": "al-other", "ts": EIGHT_YEARS, "action": "docusign.sent", "resource_type": "document_request",
         "resource_id": "dr-2"}])
    return db


def _place_request_hold(db):
    import asyncio
    return asyncio.run(retention.place_legal_hold(
        db, reference="Notice dr-1", reason="Dispute over the boarding agreement",
        scope={"collection": "document_requests", "record_id": REQUEST}, placed_by=SUPER))


def _audit_stats(run):
    return run["phases"]["legal_records_expired"]["collections"]["audit_log"]


def test_switched_on_the_legal_pass_keeps_a_held_requests_aged_audit_rows(on, storage, monkeypatch):
    _capture_audit(monkeypatch)
    db = _world_with_a_package()
    _place_request_hold(db)
    run = _run(db, actor=SUPER)
    off_db = _world_with_a_package()
    _place_request_hold(off_db)
    monkeypatch.setenv("COMMS_FEATURES", "")
    run_off = _run(off_db, actor=SUPER)
    assert _audit_stats(run)["held"] == _audit_stats(run_off)["held"] + 2
    assert _audit_stats(run)["candidates"] == _audit_stats(run_off)["candidates"] - 2


def test_with_the_hold_trace_on_too_the_package_is_counted_under_its_hold(storage, monkeypatch):
    """Two holds over audit_log, so each is counted with its own clauses (the package's range among them)."""
    import asyncio
    _capture_audit(monkeypatch)
    monkeypatch.setenv("COMMS_FEATURES", f"{SWITCH},retention_hold_trace")
    monkeypatch.delenv("RETENTION_JOB_APPLY", raising=False)
    db = _world_with_a_package()
    _place_request_hold(db)
    asyncio.run(retention.place_legal_hold(db, reference="Notice sender", reason="Who sent it",
                                           scope={"user_id": "u-sender"}, placed_by=SUPER))
    by_reference = {entry["reference"]: entry["by_phase"] for entry in _run(db, actor=SUPER)["hold_trace"]}
    assert by_reference == {"Notice dr-1": {"legal_records_expired": {"audit_log": 2}},
                            "Notice sender": {"legal_records_expired": {"audit_log": 1}}}


def test_no_account_deletion_changes_a_package_collection():
    """account_lifecycle.deletion_holds skips a hold whose named collection the deletion does not change. A package
    reaches past its hold's collection (a request hold covers audit rows), so that shortcut holds only while no
    deletion changes a package collection. If one ever does, deletion_holds must look at the package first."""
    from core import account_lifecycle
    changed = (set(account_lifecycle.deletion_rows()) | set(account_lifecycle._derived_collections())
               | {account_lifecycle._NOTICES, account_lifecycle._VISITS})
    assert not changed & set(retention._PACKAGE_COLLECTIONS)


def test_a_hold_stored_by_hand_with_an_empty_collection_or_a_number_for_its_record(on, mongo_client):
    """place_legal_hold cleans a scope, but a row written another way is read as it is: an empty collection names
    none, as it does for the record's own row, and a record id that is not a string never stops a run."""
    blank = {**_hold(record_id=REQUEST), "scope": {"collection": "", "record_id": REQUEST}}
    assert _held(REQUEST_ROWS, "document_requests", blank) == {REQUEST} | PACKAGE_COPIES
    assert _held(AUDIT_ROWS, "audit_log", blank) == PACKAGE_AUDIT | {REQUEST}
    number = {**_hold(record_id=REQUEST), "scope": {"collection": None, "record_id": 7}}
    rows = [{"id": "a-7", "resource_id": 7}, {"id": "a-7-string", "resource_id": "7"},
            {"id": "a-7-g", "resource_id": "7-g-x"}]
    assert _held(rows, "audit_log", number) == {"a-7"}
    database = mongo_client[os.environ["DB_NAME"]]
    for hold, collection, sample in ((blank, "document_requests", REQUEST_ROWS), (blank, "audit_log", AUDIT_ROWS),
                                     (number, "audit_log", rows)):
        scratch = database[f"r011b_hand_{uuid.uuid4().hex[:8]}"]
        try:
            scratch.insert_many([dict(row) for row in sample])
            clauses = retention.hold_clauses(collection, [hold])
            assert {row["id"] for row in scratch.find({"$or": clauses}, {"_id": 0, "id": 1})} == _held(
                sample, collection, hold)
        finally:
            scratch.drop()
