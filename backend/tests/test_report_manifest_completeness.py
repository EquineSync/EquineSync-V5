"""REP01a / FF-37-R010: the legacy report manifest filters before it caps.

Real MongoDB. ``POST /reports/export`` read the 250 most recently updated
records per source, filtered only those, and still said "ready", so matching
older records vanished without notice. It now uses the same bounded selection
as the native file export: every match up to the cap, and "partial" with the
source's coverage when the cap is reached.
"""
import asyncio
import uuid

import httpx
import pytest
from fastapi import FastAPI

from core import report_selection as selection
from core.mongo import mongo_client_kwargs

MANAGER = {"id": "mgr-1", "role": "barn_manager", "barn_id": "barn-a", "minor_status": "adult"}


def stall(i, status="open", barn_id="barn-a", **extra):
    return {"id": f"stall-{i:05d}", "barn_id": barn_id, "updated_at": f"2026-10-{1 + i % 27:02d}T{i % 24:02d}:00:{i % 60:02d}+00:00",
            "data": {"stall_id": f"S{i}", "horse_name": f"Horse {i}", "status": status}, **extra}


@pytest.fixture
def on_mongo(mongo_url, _require_mongo, monkeypatch):
    from motor.motor_asyncio import AsyncIOMotorClient

    async def no_audit(**kwargs):
        return None
    monkeypatch.setattr("core.audit.record", no_audit)

    def run(scenario, user=MANAGER):
        async def go():
            client = AsyncIOMotorClient(mongo_url, serverSelectionTimeoutMS=5000, **mongo_client_kwargs(mongo_url))
            db = client["es_report_manifest_test_" + uuid.uuid4().hex]
            try:
                from routes.backlog import build_router
                app = FastAPI()
                ids = iter(range(10**6))
                async def current_user():  # async like core.auth.get_current_user: the release re-reads it (FF-37-R001)
                    return user
                app.include_router(build_router(db=db, get_current_user=current_user, new_id=lambda: f"n{next(ids)}"), prefix="/api")
                async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t", timeout=120) as api:
                    await scenario(db, api)
            finally:
                await client.drop_database(db.name)
                client.close()
        asyncio.run(go())
    return run


def export(api, filters):
    return api.post("/api/reports/export", json={"name": "Holds", "module_keys": ["stall-map"], "format": "xlsx", "filters": filters})


def test_older_matches_behind_250_newer_non_matches_are_exported_and_complete(on_mongo):
    async def scenario(db, api):
        newer = [stall(i, updated_at=f"2026-10-27T{i // 60 % 24:02d}:{i % 60:02d}:00+00:00") for i in range(300)]
        older = [stall(1000 + i, status="hold", updated_at=f"2026-09-0{1 + i}T00:00:00+00:00") for i in range(5)]
        await db.stall_assignments.insert_many(newer + older + [stall(9999, status="hold", barn_id="barn-b")])
        r = await export(api, {"status": "hold"})
        assert r.status_code == 200, r.text
        body = r.json()
        assert sorted(row["id"] for row in body["rows"]) == [f"stall-{1000 + i:05d}" for i in range(5)]
        assert body["row_count"] == 5
        assert body["status"] == "export_manifest_ready" and body["complete"] is True
        assert body["sources"] == [{"module_key": "stall-map", "coverage": selection.coverage(5, True)}]
    on_mongo(scenario)


def ordered(i, **extra):
    # Strictly increasing updated_at: a higher i is more recent.
    return stall(i, status="hold", updated_at=f"2026-10-01T00:00:00+00:00".replace("00:00:00", f"{i // 3600:02d}:{i // 60 % 60:02d}:{i % 60:02d}"), **extra)


def test_a_source_past_the_cap_is_partial_keeps_the_newest_and_says_so(on_mongo):
    async def scenario(db, api):
        await db.stall_assignments.insert_many([ordered(i) for i in range(selection.CAP + 1)])
        r = await export(api, {"status": "hold"})
        body = r.json()
        assert r.status_code == 200, r.text
        assert body["row_count"] == selection.CAP
        assert body["status"] == "export_manifest_partial" and body["complete"] is False
        assert body["sources"][0]["coverage"]["state"] == "partial_due_to_source_cap"
        assert body["message"].startswith("Partial:")
        assert body["filename"].endswith("-partial.csv")
        # The one left out is the oldest match.
        assert "stall-00000" not in {row["id"] for row in body["rows"]}
    on_mongo(scenario)


def test_exactly_the_cap_is_still_complete(on_mongo):
    async def scenario(db, api):
        await db.stall_assignments.insert_many([ordered(i) for i in range(selection.CAP)])
        body = (await export(api, {"status": "hold"})).json()
        assert body["row_count"] == selection.CAP and body["complete"] is True
        assert body["status"] == "export_manifest_ready" and not body["filename"].endswith("-partial.csv")
    on_mongo(scenario)


def test_a_repeated_source_is_read_once(on_mongo):
    async def scenario(db, api):
        await db.stall_assignments.insert_many([stall(i, status="hold") for i in range(3)])
        r = await api.post("/api/reports/export", json={"name": "Holds", "module_keys": ["stall-map"] * 4,
                                                         "format": "xlsx", "filters": {"status": "hold"}})
        body = r.json()
        assert body["row_count"] == 3 and len(body["sources"]) == 1 and body["module_keys"] == ["stall-map"]
    on_mongo(scenario)


def test_an_unfiltered_small_export_is_unchanged_and_ready(on_mongo):
    async def scenario(db, api):
        await db.stall_assignments.insert_many([stall(i) for i in range(3)] + [stall(7, archived_at="2026-10-01")])
        body = (await export(api, {})).json()
        assert body["row_count"] == 3 and body["status"] == "export_manifest_ready"
        assert body["message"].startswith("Use this manifest for spreadsheet/PDF generation")
        assert set(body["rows"][0]) == {"module_key", "module_label", "collection", "id", "created_at",
                                       "updated_at", "created_by", "updated_by", "data"}
    on_mongo(scenario)


def test_the_legacy_manifest_is_never_cached(on_mongo):
    """FF-31-R006: the manifest carries the rows, so it is never kept by a browser, proxy or shared cache."""
    async def scenario(db, api):
        await db.stall_assignments.insert_one(stall(1, status="hold"))
        r = await export(api, {})
        assert r.status_code == 200, r.text
        assert r.headers["cache-control"] == "no-store, private"
    on_mongo(scenario)
