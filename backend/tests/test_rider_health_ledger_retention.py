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


# ---------------------------------------------------------------------------
# Founder answer 18 (15 Nov 2026): the consent state and the counter go 90 days after the account's deletion.
# ---------------------------------------------------------------------------

def _person_db(*users):
    """Each deleted or active person with a state row per data type and a counter; synthetic ids only."""
    db = _DB()
    db.seed("users", list(users))
    for user in users:
        db.seed(rh.CONSENT_STATE, [{"subject_user_id": user["id"], "data_type": t, "purpose": rh.PURPOSE,
                                    "action": "revoke", "seq": 3} for t in rh.DATA_TYPES])
        db.seed(rh.CONSENT_SEQ, [{"_id": user["id"], "seq": 3}])
    db.seed(rh.CONSENT_EVENTS, [_event("revoke-" + u["id"], u["id"], "revoke", 100, 100) for u in users])
    return db


def _deleted(uid, days, **extra):
    return {"id": uid, "account_status": "deleted", "deleted_at": _ago(days), "barn_id": "barn-1", **extra}


def _left(db, uid):
    return (sum(1 for r in db[rh.CONSENT_STATE].rows if r["subject_user_id"] == uid),
            sum(1 for r in db[rh.CONSENT_SEQ].rows if r["_id"] == uid))


def test_the_two_person_records_are_named_by_the_field_that_holds_the_person():
    assert retention.RIDER_HEALTH_PERSON_COLLECTIONS == {rh.CONSENT_STATE: "subject_user_id", rh.CONSENT_SEQ: "_id"}
    assert list(retention.RIDER_HEALTH_PERSON_COLLECTIONS)[-1] == rh.CONSENT_SEQ, "the counter goes last"
    assert retention._RIDER_HEALTH_READINGS == (rh.SESSIONS, rh.SAMPLES)
    assert rh.CONSENT_EVENTS not in retention.RIDER_HEALTH_PERSON_COLLECTIONS, "the ledger is a legal record"


def test_the_state_and_counter_go_ninety_days_after_deletion_and_the_ledger_stays(monkeypatch, storage):
    db = _person_db(_deleted("rider-old", 91), _deleted("rider-recent", 89),
                    {"id": "rider-active", "account_status": "active"})
    audit = _capture_audit(monkeypatch)

    dry = asyncio.run(retention.run_retention_job(db, now=NOW, apply=False, actor=SUPER))
    phase = dry["phases"]["rider_health_person_records"]
    assert (phase["candidates"], phase["purged"], phase["held"], phase["unfinished"]) == (1, 1, 0, 0)
    assert phase["rows_removed"] == {rh.CONSENT_STATE: 3, rh.CONSENT_SEQ: 1}
    assert _left(db, "rider-old") == (3, 1), "a dry run removes nothing"

    run = asyncio.run(retention.run_retention_job(db, now=NOW, apply=True, actor=SUPER))
    assert run["phases"]["rider_health_person_records"]["purged"] == 1
    assert _left(db, "rider-old") == (0, 0)
    assert _left(db, "rider-recent") == (3, 1), "within the 90 days"
    assert _left(db, "rider-active") == (3, 1), "an account that is not deleted"
    assert len(db[rh.CONSENT_EVENTS].rows) == 3, "the consent ledger is kept"
    [entry] = [a for a in audit if a["action"] == "retention.rider_health_person_records_purged"]
    assert (entry["resource_id"], entry["metadata"]["rows_removed"]) == \
        ("rider-old", {rh.CONSENT_STATE: 3, rh.CONSENT_SEQ: 1})
    assert entry["barn_id"] == retention.audit.PLATFORM_AUDIT_BARN_ID, "filed under no barn: it is health data"

    again = asyncio.run(retention.run_retention_job(db, now=NOW, apply=True, actor=SUPER))
    assert again["phases"]["rider_health_person_records"]["candidates"] == 0, "nothing left to select"


@pytest.mark.parametrize("unfinished", ["step_marked", "given_up", "readings_stored"])
def test_they_wait_while_the_rider_health_removal_is_unfinished(monkeypatch, storage, unfinished):
    extra = {"step_marked": {"deletion_cleanup_incomplete": ["rider_health"]},
             "given_up": {"rider_health_purge_failed_at": _ago(95)},
             "readings_stored": {}}[unfinished]
    db = _person_db(_deleted("rider-open", 120, **extra))
    if unfinished == "readings_stored":
        db.seed(rh.SAMPLES, [{"id": "rhx_left", "user_id": "rider-open", "data_type": "heart_rate"}])
    _capture_audit(monkeypatch)

    run = asyncio.run(retention.run_retention_job(db, now=NOW, apply=True, actor=SUPER))
    phase = run["phases"]["rider_health_person_records"]
    assert (phase["unfinished"], phase["purged"]) == (1, 0)
    assert _left(db, "rider-open") == (3, 1), "the retry still needs the counter to keep the ledger in order"

    # Once the retry has finished, a later run removes them.
    db["users"].rows[0].pop("deletion_cleanup_incomplete", None)
    db["users"].rows[0].pop("rider_health_purge_failed_at", None)
    db[rh.SAMPLES].rows.clear()
    asyncio.run(retention.run_retention_job(db, now=NOW, apply=True, actor=SUPER))
    assert _left(db, "rider-open") == (0, 0)


def test_a_hold_on_the_person_keeps_them(monkeypatch, storage):
    db = _person_db(_deleted("rider-held", 120), _deleted("rider-free", 120))
    _capture_audit(monkeypatch)
    asyncio.run(retention.place_legal_hold(db, reference="Notice 2026-41", reason="Regulator request about one rider",
                                           scope={"user_id": "rider-held"}, placed_by=SUPPORT))
    run = asyncio.run(retention.run_retention_job(db, now=NOW, apply=True, actor=SUPER))
    phase = run["phases"]["rider_health_person_records"]
    assert (phase["held"], phase["purged"]) == (1, 1)
    assert _left(db, "rider-held") == (3, 1) and _left(db, "rider-free") == (0, 0)


@pytest.mark.parametrize("scope", [{"collection": rh.CONSENT_STATE, "user_id": "rider-held"},
                                   {"collection": rh.CONSENT_SEQ, "user_id": "rider-held"},
                                   {"barn_id": "barn-held"}])
def test_a_hold_on_either_collection_or_the_barn_keeps_both_rows(monkeypatch, storage, scope):
    db = _person_db(_deleted("rider-held", 120, barn_id="barn-held"), _deleted("rider-free", 120))
    _capture_audit(monkeypatch)
    asyncio.run(retention.place_legal_hold(db, reference="Notice 2026-43", reason="Regulator request about one rider",
                                           scope=scope, placed_by=SUPPORT))
    asyncio.run(retention.run_retention_job(db, now=NOW, apply=True, actor=SUPER))
    assert _left(db, "rider-held") == (3, 1), "the state and the counter stay together"
    assert _left(db, "rider-free") == (0, 0)


def test_a_reactivated_account_keeps_both_rows_although_its_deleted_at_is_old(monkeypatch, storage):
    # Reactivation sets account_status back to active and leaves deleted_at (routes/admin_portal/users.py).
    db = _person_db(_deleted("rider-back", 120, account_status="active"), _deleted("rider-gone", 120))
    _capture_audit(monkeypatch)
    asyncio.run(retention.run_retention_job(db, now=NOW, apply=True, actor=SUPER))
    assert _left(db, "rider-back") == (3, 1), "an active account is never purged"
    assert _left(db, "rider-gone") == (0, 0)


def test_a_record_hold_on_the_counter_by_its_id_keeps_both_rows(monkeypatch, storage):
    db = _person_db(_deleted("rider-held", 120), _deleted("rider-free", 120))
    _capture_audit(monkeypatch)
    asyncio.run(retention.place_legal_hold(db, reference="Notice 2026-44", reason="Regulator request about one rider",
                                           scope={"collection": rh.CONSENT_SEQ, "record_id": "rider-held"},
                                           placed_by=SUPPORT))
    asyncio.run(retention.run_retention_job(db, now=NOW, apply=True, actor=SUPER))
    assert _left(db, "rider-held") == (3, 1) and _left(db, "rider-free") == (0, 0)


def _holds(n):
    return [{"id": f"hold-{i:03d}", "reference": f"N-{i}", "reason": "synthetic", "status": retention.HOLD_ACTIVE,
             "scope": {"collection": None, "record_id": None, "user_id": None, "barn_id": f"unrelated-barn-{i}"},
             "placed_at": _ago(1000 - i)} for i in range(n)]


def test_the_holds_read_cap_is_list_legal_holds_real_cap():
    db = _DB()
    db.seed(retention.LEGAL_HOLDS_COLLECTION, _holds(retention._HOLDS_READ_CAP + 100))
    assert len(asyncio.run(retention.active_legal_holds(db))) == retention._HOLDS_READ_CAP


def test_at_the_holds_read_cap_the_phase_removes_nothing_and_says_so(monkeypatch, storage, caplog):
    # list_legal_holds returns at most 500, newest first: at the cap an older hold may be unread, so it fails closed,
    # even when no hold covers this person and even at exactly the cap.
    db = _person_db(_deleted("rider-old-hold", 120))
    db.seed(retention.LEGAL_HOLDS_COLLECTION, _holds(retention._HOLDS_READ_CAP))
    audit = _capture_audit(monkeypatch)
    with caplog.at_level("WARNING", logger="core.retention"):
        run = asyncio.run(retention.run_retention_job(db, now=NOW, apply=True, actor=SUPER))
    phase = run["phases"]["rider_health_person_records"]
    assert phase["purged"] == 0 and "refused" in phase
    assert _left(db, "rider-old-hold") == (3, 1)
    [done] = [a for a in audit if a["action"] == "retention.run_completed"]
    assert done["metadata"]["refused"] == {"rider_health_person_records": phase["refused"]}
    assert any("rider-health person records not removed" in r.getMessage() for r in caplog.records)


def test_one_hold_below_the_cap_the_phase_runs_and_the_run_audit_names_no_refusal(monkeypatch, storage):
    db = _person_db(_deleted("rider-free", 120))
    db.seed(retention.LEGAL_HOLDS_COLLECTION, _holds(retention._HOLDS_READ_CAP - 1))
    audit = _capture_audit(monkeypatch)
    asyncio.run(retention.run_retention_job(db, now=NOW, apply=True, actor=SUPER))
    assert _left(db, "rider-free") == (0, 0)
    [done] = [a for a in audit if a["action"] == "retention.run_completed"]
    assert "refused" not in done["metadata"]


def test_a_record_hold_on_the_account_row_keeps_both_rows(monkeypatch, storage):
    # Only the account-level check matches a hold scoped to the users collection by record id (mutant M05, 15 Nov).
    db = _person_db(_deleted("rider-held", 120), _deleted("rider-free", 120))
    _capture_audit(monkeypatch)
    asyncio.run(retention.place_legal_hold(db, reference="Notice 2026-45", reason="Regulator request about one rider",
                                           scope={"collection": "users", "record_id": "rider-held"}, placed_by=SUPPORT))
    asyncio.run(retention.run_retention_job(db, now=NOW, apply=True, actor=SUPER))
    assert _left(db, "rider-held") == (3, 1) and _left(db, "rider-free") == (0, 0)


def test_the_policy_names_the_two_records():
    assert retention.policy()["rider_health_person_collections"] == {rh.CONSENT_STATE: "subject_user_id",
                                                                     rh.CONSENT_SEQ: "_id"}


def test_with_no_rider_health_records_nothing_is_selected_or_written(monkeypatch, storage):
    db = _DB()
    db.seed("users", [_deleted("rider-never", 200)])
    _capture_audit(monkeypatch)
    run = asyncio.run(retention.run_retention_job(db, now=NOW, apply=True, actor=SUPER))
    assert run["phases"]["rider_health_person_records"] == {
        "candidates": 0, "held": 0, "unfinished": 0, "purged": 0,
        "rows_removed": {rh.CONSENT_STATE: 0, rh.CONSENT_SEQ: 0}}
    assert not db.written & {rh.CONSENT_STATE, rh.CONSENT_SEQ}


def test_a_run_removes_at_most_its_limit(monkeypatch, storage):
    db = _person_db(*[_deleted(f"rider-{i}", 100) for i in range(3)])
    _capture_audit(monkeypatch)
    first = asyncio.run(retention.run_retention_job(db, now=NOW, apply=True, actor=SUPER, limit=2))
    assert first["phases"]["rider_health_person_records"]["purged"] == 2
    second = asyncio.run(retention.run_retention_job(db, now=NOW, apply=True, actor=SUPER, limit=2))
    assert second["phases"]["rider_health_person_records"]["purged"] == 1
    assert all(_left(db, f"rider-{i}") == (0, 0) for i in range(3))


def test_held_and_unfinished_accounts_first_in_order_do_not_use_up_the_limit(monkeypatch, storage):
    db = _person_db(_deleted("rider-a-held", 100),
                    _deleted("rider-b-open", 100, deletion_cleanup_incomplete=["rider_health"]),
                    _deleted("rider-c-free", 100))
    _capture_audit(monkeypatch)
    asyncio.run(retention.place_legal_hold(db, reference="Notice 2026-42", reason="Regulator request about one rider",
                                           scope={"user_id": "rider-a-held"}, placed_by=SUPPORT))
    run = asyncio.run(retention.run_retention_job(db, now=NOW, apply=True, actor=SUPER, limit=1))
    phase = run["phases"]["rider_health_person_records"]
    assert (phase["held"], phase["unfinished"], phase["purged"]) == (1, 1, 1)
    assert _left(db, "rider-c-free") == (0, 0)


@needs_mongo
def test_after_a_real_account_purge_the_ninety_day_run_leaves_only_the_ledger():
    from motor.motor_asyncio import AsyncIOMotorClient
    adult = {"id": "rider-gone", "role": "rider", "minor_status": "adult", "birthdate": "1990-04-02"}

    async def go():
        client = AsyncIOMotorClient(os.environ["INPUT_RECOVERY_TEST_MONGO_URL"], serverSelectionTimeoutMS=3000)
        db = client["es_rh_person_records_" + uuid.uuid4().hex]
        rh._indexed = False
        try:
            with patch.dict("os.environ", {"AI_FEATURES": "rider_health"}):
                await rh.record_consent(db, adult, request_id="g-" + uuid.uuid4().hex, data_type="heart_rate",
                                        action="grant", consent_text_version=rh.CURRENT_TEXT_VERSION)
                deleted_at = NOW - timedelta(days=91)
                await rh.purge_for_account(db, adult["id"], at=deleted_at.isoformat())
                await db.users.insert_one({"id": adult["id"], "account_status": "deleted",
                                           "deleted_at": deleted_at.isoformat()})
                events = await db[rh.CONSENT_EVENTS].count_documents({"subject_user_id": adult["id"]})
                assert await db[rh.CONSENT_STATE].count_documents({"subject_user_id": adult["id"]}) == 3
                assert await db[rh.CONSENT_SEQ].count_documents({"_id": adult["id"]}) == 1
                with patch("core.audit.record", new=_noop_audit):
                    run = await retention.run_retention_job(db, now=NOW, apply=True, actor=SUPER)
                assert run["phases"]["rider_health_person_records"]["purged"] == 1
                assert await db[rh.CONSENT_STATE].count_documents({"subject_user_id": adult["id"]}) == 0
                assert await db[rh.CONSENT_SEQ].count_documents({"_id": adult["id"]}) == 0
                assert await db[rh.CONSENT_EVENTS].count_documents({"subject_user_id": adult["id"]}) == events

                # Deleted again after the removal: the counter carries on from the ledger, never from 1.
                top = (await db[rh.CONSENT_EVENTS].find({"subject_user_id": adult["id"]}).sort("seq", -1)
                       .to_list(1))[0]["seq"]
                assert await rh._next_seq(db, adult["id"]) == top + 1
        finally:
            await client.drop_database(db.name)
            client.close()
            rh._indexed = False
    asyncio.run(go())


async def _noop_audit(**_kwargs):
    return None


BARN_RH = "barn_rh90"


def test_a_barn_managers_audit_read_never_shows_a_removed_riders_health_records(client, isolated_app_database):
    """The audit row of the 90-day removal is filed under the platform, so the deleted rider's barn never reads that
    they used rider health (lead, 9 Nov 2026: that fact is itself health data)."""
    from datetime import datetime, timezone
    from core.auth import create_token
    db = isolated_app_database
    gone = (datetime.now(timezone.utc) - timedelta(days=100)).isoformat()
    db.barns.insert_one({"id": BARN_RH, "name": "RH90", "status": "active", "timezone": "America/Denver"})
    db.users.insert_many([
        {"id": "rh90-manager", "email": "rh90-manager@example.test", "full_name": "Manager", "role": "barn_manager",
         "barn_id": BARN_RH, "email_verified": True, "account_status": "active", "role_status": "active",
         "minor_status": "adult"},
        {"id": "rh90-rider", "email": "deleted@example.invalid", "role": "rider", "barn_id": BARN_RH,
         "account_status": "deleted", "deleted_at": gone}])
    db[rh.CONSENT_STATE].insert_one({"subject_user_id": "rh90-rider", "data_type": "heart_rate", "purpose": rh.PURPOSE,
                                     "action": "revoke", "seq": 2})
    db[rh.CONSENT_SEQ].insert_one({"_id": "rh90-rider", "seq": 2})

    async def run():
        from core.db import db as app_db
        return await retention.run_retention_job(app_db, apply=True, trigger="test")
    result = client.portal.call(run)
    assert result["phases"]["rider_health_person_records"]["purged"] == 1
    row = db.audit_log.find_one({"action": "retention.rider_health_person_records_purged"}, {"_id": 0})
    assert row and row["resource_id"] == "rh90-rider" and row["barn_id"] == "platform"

    headers = {"Authorization": "Bearer " + create_token("rh90-manager", "barn_manager", BARN_RH)}
    got = client.get("/api/audit-logs", headers=headers, params={"limit": 200})
    assert got.status_code == 200, got.text
    items = got.json()["items"]
    assert not [r for r in items if r.get("action") == "retention.rider_health_person_records_purged"], \
        "the barn's audit read must not show the rider's rider-health removal"
    # The ordinary 90-day account purge row stays filed under the barn; it names no rider-health record.
    assert "rider_health" not in str([r for r in items if r.get("resource_id") == "rh90-rider"])
