"""A failed rider-health purge is retried, a bounded number of times, then shown to support (lead, 9 Nov 2026;
consent draft section 7.3).

Account deletion purges the person's rider-health sessions and readings. If that step fails it is flagged on the
user row; retry_rider_health_purges finishes it on the next hourly pass. A purge that keeps failing is tried at most
RIDER_HEALTH_PURGE_ATTEMPTS times, then the account is marked, retries stop, and support sees it on the admin Alerts
page and in the user drawer. Real local Mongo; synthetic people and values only.
"""
from __future__ import annotations

import asyncio
import os
import sys
import uuid
from pathlib import Path
from unittest.mock import patch

import pytest
from fastapi import FastAPI
import httpx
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
SUPPORT = {"id": "es-sup", "role": "horse_owner", "platform_role": "support_admin", "barn_id": "hq",
           "_privileged_session": proven_verdict(), "email": "sup@equinesync.test", "full_name": "Support"}
AT = "2026-11-01T10:00:00+00:00"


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


async def _seed(db):
    """flagged: the deletion flagged its purge; leftover: rows remain without a flag; clean: nothing left;
    active: a live account's data; given_up: retries already stopped."""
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
        s = _session(uid)
        await db[rh.SESSIONS].insert_one(dict(s))
        await db[rh.SAMPLES].insert_one(_sample(uid, s["id"]))


async def _held(db, uid):
    return (await db[rh.SESSIONS].count_documents({"user_id": uid})) + (await db[rh.SAMPLES].count_documents({"user_id": uid}))


def test_a_flagged_or_leftover_purge_is_finished_and_nothing_else_is_touched():
    async def check(db):
        await _seed(db)
        dry = await lifecycle.retry_rider_health_purges(db, apply=False)
        assert dry == {"due": 2, "purged": 0, "failed": 0, "stopped": 0}
        assert await _held(db, "flagged") == 2, "a dry run deletes nothing"

        counts = await lifecycle.retry_rider_health_purges(db)
        assert counts == {"due": 2, "purged": 2, "failed": 0, "stopped": 0}
        assert await _held(db, "flagged") == 0 and await _held(db, "leftover") == 0
        assert await _held(db, "active") == 2, "a live account's data is never touched"
        assert await _held(db, "given_up") == 2, "an account support owns is not retried"
        flagged = await db.users.find_one({"id": "flagged"})
        assert flagged["deletion_cleanup_incomplete"] == ["owner_tack"], "only its own step is cleared"
        # The ledger agrees: a revoke per data type, as at account deletion.
        revokes = await db[rh.CONSENT_EVENTS].count_documents({"subject_user_id": "flagged", "action": "revoke"})
        assert revokes == len(rh.DATA_TYPES)
        assert (await lifecycle.retry_rider_health_purges(db))["due"] == 0, "a second pass finds nothing"
    with_db(check)


def test_a_purge_that_keeps_failing_stops_after_the_bound_and_support_sees_it():
    async def check(db):
        await db.users.insert_one({"id": "stuck", "role": "rider", "account_status": "deleted",
                                   "deletion_cleanup_incomplete": ["rider_health"]})

        async def broken(*_a, **_k):
            raise RuntimeError("database down")
        with patch.object(rh, "purge_for_account", broken):
            for attempt in range(1, lifecycle.RIDER_HEALTH_PURGE_ATTEMPTS + 1):
                counts = await lifecycle.retry_rider_health_purges(db)
                last = attempt == lifecycle.RIDER_HEALTH_PURGE_ATTEMPTS
                assert counts == {"due": 1, "purged": 0, "failed": 1, "stopped": 1 if last else 0}, attempt
                row = await db.users.find_one({"id": "stuck"})
                assert row["rider_health_purge_attempts"] == attempt
                assert ("rider_health_purge_failed_at" in row) is last, attempt
            assert (await lifecycle.retry_rider_health_purges(db))["due"] == 0, "bounded: no sixth try"

        # Support sees it: an alert on the admin Alerts page, and the reason in the user drawer.
        from routes.admin_portal import build_router

        async def current():
            return dict(SUPPORT)
        app = FastAPI()
        app.include_router(build_router(db=db, get_current_user=current), prefix="/api")
        with patch.object(audit, "db", db):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://local") as http:
                alerts = (await http.get("/api/admin/portal/alerts")).json()["items"]
                detail = (await http.get("/api/admin/portal/users/stuck")).json()["user"]
        mine = [a for a in alerts if a["key"] == "rider_health_purge_failed"]
        assert len(mine) == 1 and mine[0]["drill_in"] == {"kind": "user", "admin_ref": "stuck"}
        assert detail["rider_health_purge_failed_at"] and detail["rider_health_purge_attempts"] == 5
    with_db(check)


def test_a_later_success_clears_the_counters():
    async def check(db):
        await db.users.insert_one({"id": "flaky", "role": "rider", "account_status": "deleted",
                                   "deletion_cleanup_incomplete": ["rider_health"]})
        real = rh.purge_for_account

        async def broken(*_a, **_k):
            raise RuntimeError("database down")
        with patch.object(rh, "purge_for_account", broken):
            await lifecycle.retry_rider_health_purges(db)
        with patch.object(rh, "purge_for_account", real):
            assert (await lifecycle.retry_rider_health_purges(db))["purged"] == 1
        row = await db.users.find_one({"id": "flaky"})
        assert row["deletion_cleanup_incomplete"] == []
        assert "rider_health_purge_attempts" not in row and "rider_health_purge_last_failed_at" not in row
    with_db(check)


def test_account_deletion_names_the_step_the_sweep_finishes():
    assert lifecycle.RIDER_HEALTH_STEP == "rider_health"
    source = Path(lifecycle.__file__).read_text(encoding="utf-8")
    assert "await _step(RIDER_HEALTH_STEP, _rider_health)" in source
