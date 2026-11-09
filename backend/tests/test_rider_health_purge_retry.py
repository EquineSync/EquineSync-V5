"""A failed rider-health purge is retried, a bounded number of times, then shown to support (lead, 9 Nov 2026;
consent draft section 7.3).

Account deletion purges the person's rider-health sessions and readings. If that step fails it is flagged on the
user row; retry_rider_health_purges finishes it on a later hourly pass. A purge that keeps failing is tried at most
RIDER_HEALTH_PURGE_ATTEMPTS times, at most once per RIDER_HEALTH_PURGE_GAP however often the API restarts; then the
account is marked, retries stop, and support (super, platform and support admins) sees it on the admin Alerts page and
in the user drawer. Once the rows are gone the mark clears and the alert ends. Real local Mongo; synthetic people and
values only.
"""
from __future__ import annotations

import asyncio
import os
import sys
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

import httpx
import pytest
from fastapi import FastAPI
from motor.motor_asyncio import AsyncIOMotorClient

TESTS = Path(__file__).resolve().parent
if str(TESTS) not in sys.path:
    sys.path.insert(0, str(TESTS))
from privileged_session_support import proven_verdict  # noqa: E402

from core import account_lifecycle as lifecycle  # noqa: E402
from core import audit  # noqa: E402
from core import rider_health as rh  # noqa: E402

pytestmark = pytest.mark.skipif(not os.environ.get("INPUT_RECOVERY_TEST_MONGO_URL"),
                                reason="Set INPUT_RECOVERY_TEST_MONGO_URL to an isolated local Mongo instance")


def _staff(role):
    return {"id": "es-" + role, "role": "horse_owner", "platform_role": role, "barn_id": "hq",
            "_privileged_session": proven_verdict(), "email": role + "@equinesync.test", "full_name": role}


AT = "2026-11-01T10:00:00+00:00"
T0 = datetime(2026, 11, 9, 12, 0, tzinfo=timezone.utc)
HOUR = timedelta(hours=1)


def _session(uid):
    return {"id": "rhs_" + uuid.uuid4().hex, "user_id": uid, "client_session_id": "c_" + uuid.uuid4().hex,
            "platform": "ios_healthkit", "device": "apple_watch", "started_at": AT, "segments": []}


def _sample(uid, sid):
    return {"id": "rhx_" + uuid.uuid4().hex, "user_id": uid, "session_id": sid, "segment_id": "segment_0001",
            "data_type": "heart_rate", "unit": "count/min", "value": 131, "start_at": AT, "end_at": AT,
            "source_sample_id": "hk_" + uuid.uuid4().hex, "basis": "observation", "created_at": AT}


def with_db(check):
    async def go():
        client = AsyncIOMotorClient(os.environ["INPUT_RECOVERY_TEST_MONGO_URL"], serverSelectionTimeoutMS=3000)
        db = client["es_rh_purge_retry_" + uuid.uuid4().hex]
        rh._indexed = False
        try:
            await check(db)
        finally:
            await client.drop_database(db.name)
            client.close()
            rh._indexed = False
    asyncio.run(go())


async def _rows(db, uid):
    s = _session(uid)
    await db[rh.SESSIONS].insert_one(dict(s))
    await db[rh.SAMPLES].insert_one(_sample(uid, s["id"]))


async def _held(db, uid):
    return (await db[rh.SESSIONS].count_documents({"user_id": uid})) + (await db[rh.SAMPLES].count_documents({"user_id": uid}))


async def _broken(*_a, **_k):
    raise RuntimeError("database down")


async def _portal(db, viewer):
    from routes.admin_portal import build_router

    async def current():
        return dict(viewer)
    app = FastAPI()
    app.include_router(build_router(db=db, get_current_user=current), prefix="/api")
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://local")


def test_a_flagged_or_leftover_purge_is_finished_and_nothing_else_is_touched():
    async def check(db):
        people = {
            "flagged": {"account_status": "deleted", "deletion_cleanup_incomplete": ["rider_health", "owner_tack"]},
            "leftover": {"account_status": "deleted"},
            "clean": {"account_status": "deleted"},
            "active": {"account_status": "active"},
            "given_up": {"account_status": "deleted", "deletion_cleanup_incomplete": ["rider_health"],
                         "rider_health_purge_attempts": 5, "rider_health_purge_failed_at": AT},
        }
        await db.users.insert_many([{"id": uid, "role": "rider", **row} for uid, row in people.items()])
        for uid in ("flagged", "leftover", "active", "given_up"):
            await _rows(db, uid)
        dry = await lifecycle.retry_rider_health_purges(db, apply=False, now=T0)
        assert dry == {"due": 2, "purged": 0, "failed": 0, "stopped": 0, "resolved": 0}
        assert await _held(db, "flagged") == 2, "a dry run deletes nothing"

        counts = await lifecycle.retry_rider_health_purges(db, now=T0)
        assert counts == {"due": 2, "purged": 2, "failed": 0, "stopped": 0, "resolved": 0}
        assert await _held(db, "flagged") == 0 and await _held(db, "leftover") == 0
        assert await _held(db, "active") == 2, "a live account's data is never touched"
        assert await _held(db, "given_up") == 2, "an account support owns is not retried"
        flagged = await db.users.find_one({"id": "flagged"})
        assert flagged["deletion_cleanup_incomplete"] == ["owner_tack"], "only its own step is cleared"
        revokes = await db[rh.CONSENT_EVENTS].count_documents({"subject_user_id": "flagged", "action": "revoke"})
        assert revokes == len(rh.DATA_TYPES), "the ledger agrees: a revoke per data type, as at account deletion"
        assert (await lifecycle.retry_rider_health_purges(db, now=T0))["due"] == 0, "a second pass finds nothing"
    with_db(check)


def test_a_purge_that_keeps_failing_stops_after_the_bound_and_support_sees_it():
    async def check(db):
        await db.users.insert_one({"id": "stuck", "role": "rider", "account_status": "deleted",
                                   "deletion_cleanup_incomplete": ["rider_health"]})
        await _rows(db, "stuck")
        with patch.object(rh, "purge_for_account", _broken):
            for attempt in range(1, lifecycle.RIDER_HEALTH_PURGE_ATTEMPTS + 1):
                now = T0 + attempt * HOUR
                counts = await lifecycle.retry_rider_health_purges(db, now=now)
                last = attempt == lifecycle.RIDER_HEALTH_PURGE_ATTEMPTS
                assert counts == {"due": 1, "purged": 0, "failed": 1, "stopped": 1 if last else 0, "resolved": 0}, attempt
                # A restart a few minutes later does not spend another try.
                assert (await lifecycle.retry_rider_health_purges(db, now=now + timedelta(minutes=9)))["due"] == 0
                row = await db.users.find_one({"id": "stuck"})
                assert row["rider_health_purge_attempts"] == attempt
                assert ("rider_health_purge_failed_at" in row) is last, attempt
            assert (await lifecycle.retry_rider_health_purges(db, now=T0 + 10 * HOUR))["due"] == 0, "no sixth try"

        support = await _portal(db, _staff("support_admin"))
        with patch.object(audit, "db", db):
            async with support as http:
                alerts = (await http.get("/api/admin/portal/alerts")).json()["items"]
                detail = (await http.get("/api/admin/portal/users/stuck")).json()["user"]
                listed = (await http.get("/api/admin/portal/users")).json()["items"]
        mine = [a for a in alerts if a["key"] == "rider_health_purge_failed"]
        assert len(mine) == 1 and mine[0]["drill_in"] == {"kind": "user", "admin_ref": "stuck"}
        assert detail["rider_health_purge_failed_at"] and detail["rider_health_purge_attempts"] == 5
        assert all("rider_health_purge_attempts" not in u and "rider_health_purge_failed_at" not in u for u in listed)

        # Billing admins and auditors see neither the alert nor the fields: that a person used rider health is
        # itself health data.
        for role in ("billing_admin", "read_only_auditor"):
            with patch.object(audit, "db", db):
                async with await _portal(db, _staff(role)) as http:
                    detail = (await http.get("/api/admin/portal/users/stuck")).json()["user"]
                    seen = await http.get("/api/admin/portal/alerts")
            assert "rider_health_purge_failed_at" not in detail and "rider_health_purge_attempts" not in detail, role
            if seen.status_code == 200:
                assert not [a for a in seen.json()["items"] if a["key"] == "rider_health_purge_failed"], role

        # Engineering removes the rows by hand: the next pass records the revokes the failed purges never wrote,
        # clears the mark, and the alert ends.
        await db[rh.SESSIONS].delete_many({"user_id": "stuck"})
        await db[rh.SAMPLES].delete_many({"user_id": "stuck"})
        assert await db[rh.CONSENT_EVENTS].count_documents({"subject_user_id": "stuck"}) == 0
        counts = await lifecycle.retry_rider_health_purges(db, now=T0 + 11 * HOUR)
        assert counts["resolved"] == 1 and counts["due"] == 0
        for data_type in rh.DATA_TYPES:
            assert await db[rh.CONSENT_EVENTS].count_documents(
                {"subject_user_id": "stuck", "action": "revoke", "data_type": data_type}) == 1, data_type
        row = await db.users.find_one({"id": "stuck"})
        assert not any(k.startswith("rider_health_purge_") for k in row) and row["deletion_cleanup_incomplete"] == []
        with patch.object(audit, "db", db):
            async with await _portal(db, _staff("support_admin")) as http:
                alerts = (await http.get("/api/admin/portal/alerts")).json()["items"]
        assert not [a for a in alerts if a["key"] == "rider_health_purge_failed"]
    with_db(check)


def test_a_later_success_clears_the_counters():
    async def check(db):
        await db.users.insert_one({"id": "flaky", "role": "rider", "account_status": "deleted",
                                   "deletion_cleanup_incomplete": ["rider_health"]})
        with patch.object(rh, "purge_for_account", _broken):
            await lifecycle.retry_rider_health_purges(db, now=T0)
        assert (await lifecycle.retry_rider_health_purges(db, now=T0 + HOUR))["purged"] == 1
        row = await db.users.find_one({"id": "flaky"})
        assert row["deletion_cleanup_incomplete"] == []
        assert not any(k.startswith("rider_health_purge_") for k in row)
    with_db(check)


def test_two_purges_at_once_leave_one_revoke_per_type():
    # The sweep can run while a deletion's own purge step does; both must leave the ledger as one purge would.
    async def check(db):
        await db.users.insert_one({"id": "both", "role": "rider", "account_status": "deleted"})
        await _rows(db, "both")
        await asyncio.gather(rh.purge_for_account(db, "both", at=AT), rh.purge_for_account(db, "both", at=AT))
        assert await _held(db, "both") == 0
        for data_type in rh.DATA_TYPES:
            assert await db[rh.CONSENT_EVENTS].count_documents(
                {"subject_user_id": "both", "action": "revoke", "data_type": data_type}) == 1, data_type
    with_db(check)


def test_no_rider_health_collections_means_no_scan_and_a_flag_is_cleared():
    async def check(db):
        await db.users.insert_one({"id": "never", "role": "rider", "account_status": "deleted",
                                   "deletion_cleanup_incomplete": ["rider_health"]})
        counts = await lifecycle.retry_rider_health_purges(db, now=T0)
        assert counts == {"due": 1, "purged": 1, "failed": 0, "stopped": 0, "resolved": 0}
        assert (await db.users.find_one({"id": "never"}))["deletion_cleanup_incomplete"] == []
        # The per-account scan is skipped when the collections are reported absent: a row it would find is not looked for.
        await db.users.insert_one({"id": "unflagged", "role": "rider", "account_status": "deleted"})
        await _rows(db, "unflagged")

        async def absent(_db):
            return False
        with patch.object(rh, "_has_collections", absent):
            assert (await lifecycle.retry_rider_health_purges(db, apply=False, now=T0))["due"] == 0
        assert (await lifecycle.retry_rider_health_purges(db, apply=False, now=T0))["due"] == 1
    with_db(check)


def test_a_resolved_account_whose_ledger_cannot_be_written_stays_marked():
    async def check(db):
        await db.users.insert_one({"id": "half", "role": "rider", "account_status": "deleted",
                                   "deletion_cleanup_incomplete": ["rider_health"], "rider_health_purge_attempts": 5,
                                   "rider_health_purge_failed_at": AT})
        await db[rh.CONSENT_EVENTS].insert_one({"id": "seed", "kind": "consent", "subject_user_id": "other"})
        with patch.object(rh, "purge_for_account", _broken):
            counts = await lifecycle.retry_rider_health_purges(db, now=T0)
        assert counts["resolved"] == 0 and counts["failed"] == 1
        assert (await db.users.find_one({"id": "half"}))["rider_health_purge_failed_at"] == AT
    with_db(check)
