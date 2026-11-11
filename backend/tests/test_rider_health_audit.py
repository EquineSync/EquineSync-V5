"""Rider-health audit rows stay off the barn (lead, 9 Nov 2026; consent draft section 7.2).

That a named rider turned heart rate on, or deleted their readings, is itself health data. The rows are filed under
no barn, so a barn's audit read (barn admin, barn manager) never shows them. The rider's own export and EquineSync
support read audit rows by actor, so they still see them. Synthetic people only.
"""
from __future__ import annotations

import os
import sys
import uuid
from pathlib import Path
from unittest.mock import patch

import httpx
import pytest
from fastapi import FastAPI

TESTS = Path(__file__).resolve().parent
if str(TESTS) not in sys.path:
    sys.path.insert(0, str(TESTS))
from test_rider_health import ADULT, ON, Harness, run  # noqa: E402

from core import audit  # noqa: E402

pytestmark = pytest.mark.skipif(not os.environ.get("INPUT_RECOVERY_TEST_MONGO_URL"),
                                reason="Set INPUT_RECOVERY_TEST_MONGO_URL to an isolated local Mongo instance")

BARN_STAFF = [{"id": "barn-admin-1", "role": "admin", "barn_id": ADULT["barn_id"], "email": "admin@example.test"},
              {"id": "barn-manager-1", "role": "barn_manager", "barn_id": ADULT["barn_id"], "email": "mgr@example.test"}]


async def _barn_audit_read(db, viewer):
    from routes.audit import build_router

    async def current():
        return dict(viewer)
    app = FastAPI()
    app.include_router(build_router(db=db, get_current_user=current), prefix="/api")
    # The route's own audit_logs.view row goes to the module's db: keep it in this test's database.
    with patch.object(audit, "db", db):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://local") as http:
            r = await http.get("/api/audit-logs", params={"limit": 200})
    assert r.status_code == 200, r.text
    return r.json()["items"]


def test_a_barn_never_sees_a_rider_turn_heart_rate_on_but_the_rider_and_support_do():
    async def go():
        with patch.dict("os.environ", ON):
            async with Harness() as h:
                assert (await h.grant("workout")).status_code == 200
                assert (await h.grant("heart_rate")).status_code == 200
                assert (await h.grant("heart_rate", action="revoke")).status_code == 200
                deleted = await h.http.post("/api/rider-health/data/delete", json={
                    "request_id": uuid.uuid4().hex, "data_types": ["heart_rate"]})
                assert deleted.status_code == 200, deleted.text
                # A control row the same rider writes in their barn: the barn read must work at all.
                await audit.record(action="horse.viewed", user=dict(ADULT), resource_type="horse", resource_id="h1",
                                   _db=h.db)

                rows = await h.db.audit_log.find({"action": {"$regex": "^rider_health\\."}}, {"_id": 0}).to_list(50)
                actions = sorted(r["action"] for r in rows)
                assert actions == ["rider_health.consent.grant", "rider_health.consent.grant",
                                   "rider_health.consent.revoke", "rider_health.data.delete"], actions
                assert {r["barn_id"] for r in rows} == {audit.PLATFORM_AUDIT_BARN_ID}
                assert {r["actor_user_id"] for r in rows} == {ADULT["id"]}

                for viewer in BARN_STAFF:
                    seen = await _barn_audit_read(h.db, viewer)
                    assert "horse.viewed" in {r["action"] for r in seen}, viewer["role"]
                    assert not [r for r in seen if str(r.get("action", "")).startswith("rider_health")
                                or r.get("resource_type") == "rider_health"], viewer["role"]

                # Each barn read was itself recorded, under that barn.
                views = await h.db.audit_log.find({"action": "audit_logs.view"}, {"_id": 0}).to_list(10)
                assert len(views) == 2 and {v["barn_id"] for v in views} == {ADULT["barn_id"]}
                # The rider's own account export still carries them.
                from core.account_lifecycle import export_user_data
                export = await export_user_data(h.db, dict(ADULT))
                assert sum(1 for r in export["audit_log_about_me"] if r["action"].startswith("rider_health.")) == 4
                # EquineSync support's account view (FD-31) reads by actor too.
                from core.platform_assist import account_view
                view = await account_view(h.db, ADULT["id"])
                assert sum(1 for r in view["recent_audit"] if r["action"].startswith("rider_health.")) == 4
    run(go())
