"""FF-10-R010 (plan #1700, G-007): a vet record create carries a request id, behind CARE_ORDER_OPERATIONS_ENABLED.

The lead's word on #1700 (7884348577), on #2056's model (core/medication_orders.py). A retry with the same request id
returns the one original record, and writes nothing, only after the person's standing for the horse has been decided
again exactly as the first write decided it (routes/care.create_vet: barn staff, a horse they can read). The same id for
other words or another horse is refused (409 vet_request_reused), and for a record made in another barn too. Each
person's ids are their own. A unique partial index on (created_by_user_id, request_id) makes two creates at once one
record. With the switch off, a request id is ignored, as before. No request record is kept: a retry after the record is
deleted makes a new one. No screen creates vet records today, so the key is server-side only. Real app and MongoDB."""
from __future__ import annotations

import asyncio
import json
import os

import pytest
from fastapi import HTTPException
from motor.motor_asyncio import AsyncIOMotorClient

from test_c103_minor_owner_writes import BARN, _headers
from test_medication_order_authors import barn  # noqa: F401  (barn is a fixture)

RID = "vet-retry-0001"
OPERATIONS_ENV = "CARE_ORDER_OPERATIONS_ENABLED"
VET = {"type": "checkup", "title": "Spring check", "date": "2026-12-20", "vet_name": "Dr. Lane",
       "notes": "Sound on both reins", "document_url": "https://example.test/report.pdf", "cost": 120.0}


@pytest.fixture
def ops(barn, monkeypatch):  # noqa: F811
    monkeypatch.setenv(OPERATIONS_ENV, "1")
    return barn


@pytest.fixture
def ops_off(barn, monkeypatch):  # noqa: F811
    monkeypatch.delenv(OPERATIONS_ENV, raising=False)   # off whatever the shell exports
    return barn


def _post(client, uid="manager", role="barn_manager", horse="h_adult", request_id=RID, **fields):
    body = {"horse_id": horse, **VET, **fields}
    if request_id is not None:
        body["request_id"] = request_id
    return client.post("/api/vet-records", headers=_headers(uid, role), json=body)


def _count(db):
    return db.vet_records.count_documents({})


def _vr():
    """The module under test, read inside each test so that on main each test fails at its own check."""
    from core import vet_records
    return vet_records


# --- the switch ------------------------------------------------------------------------------------------------------

def test_with_the_switch_off_one_request_id_writes_two_records(client, ops_off):
    """The lead's pin of the switch's meaning: off, a retry is a second record, as it is today."""
    first, again = _post(client), _post(client)
    assert first.status_code == again.status_code == 200, (first.text, again.text)
    assert first.json()["id"] != again.json()["id"]
    assert _count(ops_off) == 2
    for row in ops_off.vet_records.find({}, {"_id": 0}):
        assert "request_id" not in row
    assert "request_id" not in first.json()


def test_with_the_switch_off_an_unusable_request_id_is_ignored_as_today(client, ops_off, monkeypatch):
    async def never(db):
        raise AssertionError("the switch is off: no index is made")
    monkeypatch.setattr(_vr(), "ensure_request_index", never)   # not the index's presence: indexes outlive a test
    made = _post(client, request_id="x")
    assert made.status_code == 200, made.text


# --- one record per request ------------------------------------------------------------------------------------------

@pytest.mark.parametrize("uid,role", [("manager", "barn_manager"), ("owner_boss", "barn_owner")])
def test_a_retry_returns_the_one_original_record(client, ops, uid, role):
    first = _post(client, uid, role)
    assert first.status_code == 200, first.text
    again = _post(client, uid, role)
    assert again.status_code == 200, again.text
    assert again.json() == first.json()
    assert _count(ops) == 1
    stored = ops.vet_records.find_one({"id": first.json()["id"]}, {"_id": 0})
    assert stored["request_id"] == RID and stored["created_by_user_id"] == uid


def test_a_retry_with_the_same_words_entered_differently_is_the_same_record(client, ops):
    first = _post(client)
    again = _post(client, title=" Spring check ", vet_name="Dr. Lane ", cost=120)
    assert again.status_code == 200, again.text
    assert again.json() == first.json() and _count(ops) == 1


@pytest.mark.parametrize("change", [{"type": "vaccination"}, {"title": "Autumn check"}, {"date": "2026-12-21"},
                                    {"vet_name": "Dr. Moss"}, {"notes": "Lame left fore"},
                                    {"document_url": "https://example.test/other.pdf"}, {"cost": 95.0},
                                    {"horse": "h_minor"}])
def test_the_same_request_id_for_another_record_is_refused(client, ops, change):
    first = _post(client)
    assert first.status_code == 200, first.text
    horse = change.pop("horse", "h_adult")
    refused = _post(client, horse=horse, **change)
    assert refused.status_code == 409, refused.text
    assert refused.json()["detail"] == {"code": "vet_request_reused", "message": _vr().REQUEST_REUSED}
    assert first.json()["id"] not in refused.text
    assert _count(ops) == 1
    assert ops.vet_records.find_one({"id": first.json()["id"]}, {"_id": 0})["title"] == "Spring check"


def test_a_retry_finds_its_record_by_the_index_not_a_scan(client, ops):
    """The review of a6e1d74a: an equality on request_id alone doesn't satisfy the index's partial filter, so MongoDB
    scanned the whole collection on every keyed create."""
    assert _post(client).status_code == 200
    plan = ops.vet_records.find(_vr().request_filter("manager", RID)).explain()["queryPlanner"]["winningPlan"]
    assert _vr().REQUEST_INDEX in json.dumps(plan), plan


def test_a_retry_after_its_record_was_corrected_still_returns_it(client, ops, monkeypatch):
    """A clinical correction rewrites the record's words in place and keeps what each replaced: the retry is matched
    against the record as first written, and gets the record as it reads now."""
    from core import hlc_features
    monkeypatch.setenv(hlc_features.ENV_VAR, "clinical_corrections,historical_attribution")
    first = _post(client)
    fixed = client.post(f"/api/vet-records/{first.json()['id']}/correction",
                        headers=_headers("manager", "barn_manager"),
                        json={"version": 0, "changes": {"title": "Spring check, left fore"},
                              "reason": "Typed the wrong visit name", "evidence_on_file": True})
    assert fixed.status_code == 200, fixed.text
    again = _post(client)
    assert again.status_code == 200, again.text
    assert again.json()["id"] == first.json()["id"] and again.json()["title"] == "Spring check, left fore"
    assert _count(ops) == 1


def test_someone_who_has_since_lost_their_standing_learns_nothing_from_a_retry(client, ops):
    first = _post(client)
    assert first.status_code == 200, first.text
    ops.users.update_one({"id": "manager"}, {"$set": {"role": "rider"}})
    refused = _post(client, role="rider")
    assert refused.status_code == 403, refused.text
    assert first.json()["id"] not in refused.text and _count(ops) == 1


def test_a_retry_for_a_horse_now_out_of_reach_learns_nothing(client, ops):
    first = _post(client)
    assert first.status_code == 200, first.text
    ops.horses.update_one({"id": "h_adult"}, {"$set": {"barn_id": "barn_c103_b"}})
    refused = _post(client)
    assert refused.status_code == 404, refused.text
    assert first.json()["id"] not in refused.text and _count(ops) == 1


def test_each_persons_request_ids_are_their_own(client, ops):
    mine, theirs = _post(client), _post(client, "owner_boss", "barn_owner")
    assert mine.status_code == theirs.status_code == 200, (mine.text, theirs.text)
    assert mine.json()["id"] != theirs.json()["id"] and _count(ops) == 2
    assert _post(client).json() == mine.json()


@pytest.mark.parametrize("request_id", ["short", "x" * 129, "has a space in it", "slash/in/the/id", 12345678,
                                        ["vet-retry-0001"]])
def test_an_unusable_request_id_is_refused(client, ops, request_id):
    refused = _post(client, request_id=request_id)
    assert (refused.status_code, refused.json()["detail"]) == (422, _vr().REQUEST_ID_INVALID)
    assert _count(ops) == 0


def test_without_a_request_id_each_save_is_its_own_record(client, ops):
    first, again = _post(client, request_id=None), _post(client, request_id=None)
    assert first.json()["id"] != again.json()["id"] and _count(ops) == 2
    assert "request_id" not in ops.vet_records.find_one({"id": first.json()["id"]})


def test_saves_without_a_request_id_after_one_with_are_each_their_own_record(client, ops):
    """The index covers only records that carry a request id: once it is made, saves without one are still each their
    own record, however many one person makes."""
    first = _post(client)
    plain, again = _post(client, request_id=None), _post(client, request_id=None)
    assert first.status_code == plain.status_code == again.status_code == 200, (first.text, plain.text, again.text)
    assert len({first.json()["id"], plain.json()["id"], again.json()["id"]}) == 3 and _count(ops) == 3


def test_a_clinical_correction_still_takes_no_request_id(client, ops):
    """The create-only subclass leaves VetRecordIn as it was: it also validates clinical corrections."""
    from routes.care import VetRecordIn
    assert "request_id" not in VetRecordIn.model_fields


# --- the core: two at once, another barn, no index -------------------------------------------------------------------

MANAGER = {"id": "manager", "role": "barn_manager", "barn_id": BARN, "full_name": "manager"}


def _doc(barn_id=BARN, **fields):
    from core.helpers import new_id
    return {"id": new_id(), "horse_id": "h_adult", "created_at": "2026-12-20T10:00:00+00:00",
            "barn_id": barn_id, "created_by_user_id": "manager", **VET, **fields}


def _core(db, *calls, wrap=None):
    async def go():
        mongo = AsyncIOMotorClient(os.environ["MONGO_URL"])
        handle = wrap(mongo[db.name]) if wrap else mongo[db.name]
        try:
            async def one(doc, request_id):
                try:
                    return await _vr().create_vet_record(handle, MANAGER, doc, request_id=request_id)
                except Exception as error:   # noqa: BLE001 - a refusal or a crash is an outcome the test reads
                    return error
            return await asyncio.gather(*(one(*call) for call in calls))
        finally:
            mongo.close()
    return asyncio.run(go())


def test_two_retries_at_once_make_one_record(client, ops):
    outcomes = _core(ops, *[(_doc(), RID) for _ in range(4)])
    assert all(isinstance(o, dict) for o in outcomes), outcomes
    assert len({o["id"] for o in outcomes}) == 1
    assert _count(ops) == 1


def test_two_different_records_at_once_under_one_request_id_make_one(client, ops):
    outcomes = _core(ops, (_doc(), RID), (_doc(title="Autumn check"), RID), (_doc(), RID),
                     (_doc(title="Autumn check"), RID))
    made = [o for o in outcomes if isinstance(o, dict)]
    refused = [o for o in outcomes if not isinstance(o, dict)]
    assert made and refused, outcomes
    assert len({o["id"] for o in made}) == 1 and len({o["title"] for o in made}) == 1
    assert all(isinstance(o, HTTPException) and o.status_code == 409 and o.detail["code"] == "vet_request_reused"
               for o in refused), refused
    assert _count(ops) == 1


def test_a_retry_whose_record_was_made_in_another_barn_is_refused_not_repeated(client, ops):
    (first,) = _core(ops, (_doc(), RID))
    assert isinstance(first, dict), first
    (refused,) = _core(ops, (_doc(barn_id="barn_c103_b"), RID))
    assert isinstance(refused, HTTPException) and refused.status_code == 409, refused
    assert refused.detail == {"code": "vet_request_other_barn", "message": _vr().REQUEST_OTHER_BARN}
    assert first["id"] not in str(refused.detail) and _count(ops) == 1


def test_without_its_index_a_request_is_refused_not_written_twice(client, ops, monkeypatch):
    monkeypatch.setattr(_vr(), "_request_index_ready", set(), raising=False)

    class NoIndex:
        def __init__(self, db):
            self._db = db

        def __getattr__(self, name):
            target = getattr(self._db, name)
            if name != "vet_records":
                return target

            class Records:
                def __getattr__(self, attr):
                    return getattr(target, attr)

                async def create_index(self, *args, **kwargs):
                    raise RuntimeError("no index")
            return Records()

        def __getitem__(self, name):
            return self.__getattr__(name)

    (outcome,) = _core(ops, (_doc(), RID), wrap=NoIndex)
    assert isinstance(outcome, HTTPException) and outcome.status_code == 503, outcome
    assert outcome.detail == _vr().INDEX_UNAVAILABLE
    assert _count(ops) == 0


def test_the_fields_a_retry_must_match_are_fixed(client, ops):
    """A field added to VetRecordIn later must be added here on purpose, or a retry would ignore it."""
    from routes.care import VetRecordIn
    assert _vr().REQUEST_FIELDS == ("horse_id", "type", "title", "date", "vet_name", "notes", "document_url", "cost")
    assert set(_vr().REQUEST_FIELDS) == set(VetRecordIn.model_fields)
