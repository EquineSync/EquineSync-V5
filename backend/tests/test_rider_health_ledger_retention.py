"""The rider-health consent ledger is a seven-year legal record, counted from when it stopped being relied on
(lead, 9 Nov 2026; consent draft section 7.4).

docs/SERVICE_PROVIDER_REGISTER.md section 2 puts "consent and attestation records" in the legal class: seven years,
then irreversible deletion unless a legal hold applies. rider_health_consent_events joins
core/retention.LEGAL_RECORD_COLLECTIONS keyed on retention_from, which core/rider_health stamps on a revoke or a
deletion record when it is made and on a grant only when a later event replaces it. A grant still in force is never
selected, so the job never removes the consent that collection rests on. A hold on the person matches the ledger's
subject_user_id. Synthetic rows only.
"""
from __future__ import annotations

import asyncio
import os
import sys
import uuid
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch

import pytest

TESTS = Path(__file__).resolve().parent
if str(TESTS) not in sys.path:
    sys.path.insert(0, str(TESTS))
from test_community_help import _DB, _capture_audit  # noqa: E402
from test_retention_job import NOW, SUPER, SUPPORT, storage  # noqa: E402,F401

from core import retention  # noqa: E402
from core import rider_health as rh  # noqa: E402


def _ago(days):
    return (NOW - timedelta(days=days)).isoformat()


def _event(eid, subject, action, created_days, retention_days=None):
    row = {"id": eid, "kind": "consent", "subject_user_id": subject, "request_id": "r-" + eid,
           "data_type": "heart_rate", "purpose": rh.PURPOSE, "action": action, "seq": 1,
           "consent_text_version": "rider-health-placeholder-v0" if action == "grant" else None,
           "created_at": _ago(created_days)}
    if retention_days is not None:
        row["retention_from"] = _ago(retention_days)
    return row


def _db():
    db = _DB()
    db.seed(rh.CONSENT_EVENTS, [
        _event("grant-in-force", "rider-a", "grant", 9 * 365),                        # never replaced: kept
        _event("grant-replaced-long-ago", "rider-a", "grant", 10 * 365, 8 * 365),     # replaced 8 years ago: goes
        _event("revoke-old", "rider-a", "revoke", 8 * 365, 8 * 365),                  # made 8 years ago: goes
        _event("grant-replaced-lately", "rider-c", "grant", 9 * 365, 2 * 365),       # replaced 2 years ago: kept
        _event("revoke-held", "rider-b", "revoke", 8 * 365, 8 * 365),                 # rider-b is under a hold
    ])
    return db


def _ids(db):
    return sorted(r["id"] for r in db[rh.CONSENT_EVENTS].rows)


def test_the_consent_ledger_is_a_legal_record_counted_from_retention_from():
    assert retention.LEGAL_RECORD_COLLECTIONS[rh.CONSENT_EVENTS] == "retention_from"
    assert rh.CONSENT_EVENTS not in retention.SOFT_DELETE_COLLECTIONS
    assert rh.CONSENT_EVENTS not in retention.DELETED_ACCOUNT_COLLECTIONS
    assert "subject_user_id" in retention._USER_FIELDS


def test_only_events_no_longer_relied_on_for_seven_years_go_and_a_held_persons_stay(monkeypatch, storage):
    db = _db()
    _capture_audit(monkeypatch)
    asyncio.run(retention.place_legal_hold(db, reference="Notice 2026-40", reason="Regulator request about one rider",
                                           scope={"user_id": "rider-b"}, placed_by=SUPPORT))
    dry = asyncio.run(retention.run_retention_job(db, now=NOW, apply=False, actor=SUPER))
    ledger = dry["phases"]["legal_records_expired"]["collections"][rh.CONSENT_EVENTS]
    # candidates counts only unheld rows: the held row is left out of the batch and counted under held.
    assert (ledger["candidates"], ledger["held"], ledger["purged"]) == (2, 1, 2)
    assert len(_ids(db)) == 5, "a dry run removes nothing"

    asyncio.run(retention.run_retention_job(db, now=NOW, apply=True, actor=SUPER))
    assert _ids(db) == ["grant-in-force", "grant-replaced-lately", "revoke-held"]


needs_mongo = pytest.mark.skipif(not os.environ.get("INPUT_RECOVERY_TEST_MONGO_URL"),
                                 reason="Set INPUT_RECOVERY_TEST_MONGO_URL to an isolated local Mongo instance")


@needs_mongo
def test_the_ledger_stamps_when_each_event_stops_being_relied_on():
    from motor.motor_asyncio import AsyncIOMotorClient
    adult = {"id": "rider-adult", "role": "rider", "minor_status": "adult", "birthdate": "1990-04-02"}

    async def go():
        client = AsyncIOMotorClient(os.environ["INPUT_RECOVERY_TEST_MONGO_URL"], serverSelectionTimeoutMS=3000)
        db = client["es_rh_ledger_retention_" + uuid.uuid4().hex]
        rh._indexed = False
        try:
            with patch.dict("os.environ", {"AI_FEATURES": "rider_health"}):
                async def ledger():
                    return {r["id"]: r for r in await db[rh.CONSENT_EVENTS].find({}, {"_id": 0}).to_list(50)}
                text = rh.CURRENT_TEXT_VERSION
                first, _ = await rh.record_consent(db, adult, request_id="g1-" + uuid.uuid4().hex,
                                                   data_type="heart_rate", action="grant", consent_text_version=text)
                energy, _ = await rh.record_consent(db, adult, request_id="g2-" + uuid.uuid4().hex,
                                                    data_type="active_energy", action="grant", consent_text_version=text)
                rows = await ledger()
                assert "retention_from" not in rows[first["id"]] and "retention_from" not in rows[energy["id"]], \
                    "a grant in force is never a retention candidate"

                revoke, _ = await rh.record_consent(db, adult, request_id="r1-" + uuid.uuid4().hex,
                                                    data_type="heart_rate", action="revoke", consent_text_version=None)
                rows = await ledger()
                assert rows[first["id"]]["retention_from"] == revoke["created_at"], "relied on until the revoke"
                assert rows[revoke["id"]]["retention_from"] == revoke["created_at"]
                assert "retention_from" not in rows[energy["id"]], "another type's grant is untouched"

                deletion = await rh.delete_data(db, adult, request_id="d1-" + uuid.uuid4().hex, data_types=["heart_rate"])
                assert deletion["data_types"] == ["heart_rate"]
                record = next(r for r in (await ledger()).values() if r.get("kind") == "delete")
                assert record["retention_from"] == record["created_at"]

                # Account deletion revokes everything: the grant still in force now counts from that moment.
                await rh.purge_for_account(db, adult["id"], at="2026-11-09T15:00:00+00:00")
                rows = await ledger()
                assert rows[energy["id"]]["retention_from"] == "2026-11-09T15:00:00+00:00"
                stamped = [r for r in rows.values() if r.get("kind") == "consent"]
                assert all(r.get("retention_from") for r in stamped), "after account deletion every event counts down"
        finally:
            await client.drop_database(db.name)
            client.close()
            rh._indexed = False
    asyncio.run(go())


@needs_mongo
def test_a_revoked_grant_is_kept_while_the_readings_it_authorized_are_stored():
    # A revoke stops collection but deletes nothing: the grant stays the record of consent for the readings still
    # held, and starts counting down only when they are deleted.
    from motor.motor_asyncio import AsyncIOMotorClient
    adult = {"id": "rider-kept", "role": "rider", "minor_status": "adult", "birthdate": "1990-04-02"}

    async def go():
        client = AsyncIOMotorClient(os.environ["INPUT_RECOVERY_TEST_MONGO_URL"], serverSelectionTimeoutMS=3000)
        db = client["es_rh_ledger_reliance_" + uuid.uuid4().hex]
        rh._indexed = False
        try:
            text = rh.CURRENT_TEXT_VERSION
            grant, _ = await rh.record_consent(db, adult, request_id="g-" + uuid.uuid4().hex,
                                               data_type="heart_rate", action="grant", consent_text_version=text)
            await db[rh.SAMPLES].insert_one({"id": "rhx_kept", "user_id": adult["id"], "session_id": "rhs_1",
                                             "segment_id": "segment_0001", "data_type": "heart_rate",
                                             "unit": "count/min", "value": 128, "start_at": grant["created_at"],
                                             "end_at": grant["created_at"], "source_sample_id": "hk_kept",
                                             "basis": "observation", "created_at": grant["created_at"]})
            revoke, _ = await rh.record_consent(db, adult, request_id="r-" + uuid.uuid4().hex,
                                                data_type="heart_rate", action="revoke", consent_text_version=None)
            stored = await db[rh.CONSENT_EVENTS].find_one({"id": grant["id"]})
            assert "retention_from" not in stored, "its readings are still stored"
            assert (await db[rh.CONSENT_EVENTS].find_one({"id": revoke["id"]}))["retention_from"] == revoke["created_at"]

            await rh.delete_data(db, adult, request_id="d-" + uuid.uuid4().hex, data_types=["heart_rate"])
            record = await db[rh.CONSENT_EVENTS].find_one({"kind": "delete", "subject_user_id": adult["id"]})
            stored = await db[rh.CONSENT_EVENTS].find_one({"id": grant["id"]})
            assert stored["retention_from"] == record["completed_at"] >= revoke["created_at"], \
                "counts down from the deletion that removed what it authorized"
        finally:
            await client.drop_database(db.name)
            client.close()
            rh._indexed = False
    asyncio.run(go())
