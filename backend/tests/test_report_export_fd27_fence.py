"""FD-27 in the report exports (the lead on #1700, 16 Dec 2026): an export shows a reader no more than their own screens
show them (#1962). A custodian the horse's owner removed exports no row of that horse from the sources keyed by a
horse: the roster (on ``id``), provider assignments and service requests (on ``horse_id``, the reader's own requests
included), and tasks (on ``linked_horse_ids``, as ``/tasks/today``). The barn's own records (invoices and the rest)
keep the barn's full view. A reader the fence doesn't reach exports as before, from the same query. Real MongoDB,
both report routers, as test_ff37_export_fences."""
import asyncio
import uuid

import httpx
import pytest
from fastapi import FastAPI

from core import report_exports as rx
from core.mongo import mongo_client_kwargs

BARN = "barn-fd27-rx"
REMOVED = {"id": "mgr-removed", "role": "barn_manager", "barn_id": BARN, "minor_status": "adult"}
OTHER = {"id": "mgr-other", "role": "barn_manager", "barn_id": BARN, "minor_status": "adult"}
STAMP = "2026-12-01T09:00:00+00:00"


async def seed(db):
    await db.barns.insert_one({"id": BARN, "name": "Fence Barn", "status": "active", "timezone": "UTC"})
    await db.horses.insert_many([
        {"id": "h_fenced", "barn_id": BARN, "name": "Fenced", "status": "active", "owner_id": "owner-1",
         "removed_custodian_user_ids": [REMOVED["id"]], "created_at": STAMP},
        {"id": "h_open", "barn_id": BARN, "name": "Open", "status": "active", "owner_id": "owner-2", "created_at": STAMP}])
    await db.horse_provider_assignments.insert_many([
        {"id": f"hpa-{h}", "barn_id": BARN, "horse_id": h, "provider_id": "sp-1", "provider_name": "Dr. Avery",
         "category": "vet", "status": "active", "created_at": STAMP} for h in ("h_fenced", "h_open")])
    await db.service_requests.insert_many([
        {"id": "sr-fenced", "barn_id": BARN, "horse_id": "h_fenced", "provider_id": "sp-1", "category": "vet",
         "status": "new", "created_at": STAMP},
        {"id": "sr-fenced-mine", "barn_id": BARN, "horse_id": "h_fenced", "provider_id": "sp-1", "category": "vet",
         "status": "new", "requested_by": REMOVED["id"], "created_at": STAMP},   # the reader's own request
        {"id": "sr-open", "barn_id": BARN, "horse_id": "h_open", "provider_id": "sp-1", "category": "vet",
         "status": "new", "created_at": STAMP}])
    await db.tasks.insert_many([
        {"id": tid, "barn_id": BARN, "title": tid, "category": "feed", "status": "scheduled", "priority": "standard",
         "scheduled_at": STAMP, "created_at": STAMP, "linked_horse_ids": horses}
        for tid, horses in (("t-fenced", ["h_fenced"]), ("t-open", ["h_open"]), ("t-both", ["h_open", "h_fenced"]),
                            ("t-yard", []))])
    await db.invoices.insert_one({"id": "inv-fenced", "barn_id": BARN, "horse_id": "h_fenced", "horse_name": "Fenced",
                                  "owner_id": "owner-1", "status": "sent", "total": 120.0, "created_at": STAMP})


@pytest.fixture
def on_mongo(mongo_url, _require_mongo, monkeypatch):
    from motor.motor_asyncio import AsyncIOMotorClient

    async def record(**kwargs):
        return None
    monkeypatch.setattr("core.audit.record", record)

    def run(scenario, user):
        async def current_user():
            return dict(user)

        async def go():
            client = AsyncIOMotorClient(mongo_url, serverSelectionTimeoutMS=5000, **mongo_client_kwargs(mongo_url))
            db = client["es_fd27_rx_" + uuid.uuid4().hex]
            try:
                from routes.backlog import build_router as backlog_router
                from routes.report_exports import build_router as exports_router
                app = FastAPI()
                ids = iter(range(10**6))
                app.include_router(backlog_router(db=db, get_current_user=current_user,
                                                  new_id=lambda: f"n{next(ids)}"), prefix="/api")
                app.include_router(exports_router(db=db, get_current_user=current_user), prefix="/api")
                await seed(db)
                async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t",
                                             timeout=120) as api:
                    await scenario(db, api)
            finally:
                await client.drop_database(db.name)
                client.close()
        asyncio.run(go())
    return run


async def exported(api, family, **body):
    answer = await api.post(f"/api/reports/families/{family}/export", json={"format": "manifest", **body})
    assert answer.status_code == 200, answer.text
    return {section["title"]: sorted(row["id"] for row in section["rows"]) for section in answer.json()["sections"]}


def test_a_removed_manager_exports_no_row_of_the_fenced_horse(on_mongo):
    async def scenario(db, api):
        provider, horse, task = (await exported(api, "provider"), await exported(api, "horse"),
                                 await exported(api, "task"))
        assert provider["Horse assignments"] == ["hpa-h_open"]
        assert provider["Service requests"] == ["sr-open"]   # their own request on that horse included
        assert horse["Horses"] == ["h_open"]
        assert task["Tasks"] == ["t-open", "t-yard"]          # as /tasks/today: a task naming the horse at all
    on_mongo(scenario, REMOVED)


def test_a_manager_the_fence_does_not_reach_exports_every_row_as_before(on_mongo):
    async def scenario(db, api):
        provider, horse, task = (await exported(api, "provider"), await exported(api, "horse"),
                                 await exported(api, "task"))
        assert provider["Horse assignments"] == ["hpa-h_fenced", "hpa-h_open"]
        assert provider["Service requests"] == ["sr-fenced", "sr-fenced-mine", "sr-open"]
        assert horse["Horses"] == ["h_fenced", "h_open"]
        assert task["Tasks"] == ["t-both", "t-fenced", "t-open", "t-yard"]
    on_mongo(scenario, OTHER)


def test_the_barns_own_records_keep_the_barns_full_view(on_mongo):
    async def scenario(db, api):
        finance = await exported(api, "finance")
        assert finance["Owner invoices"] == ["inv-fenced"]   # the barn's own record of what it billed
    on_mongo(scenario, REMOVED)


def test_a_filter_naming_the_fenced_horse_finds_nothing_for_the_removed_manager(on_mongo):
    async def scenario(db, api):
        provider = await exported(api, "provider", filters={"horse_id": "h_fenced"})
        assert provider["Service requests"] == [] and provider["Horse assignments"] == []
    on_mongo(scenario, REMOVED)


def test_the_preview_counts_what_the_download_would_hold(on_mongo, monkeypatch):
    monkeypatch.setenv("COMMS_FEATURES", "report_settings")

    async def scenario(db, api):
        answer = await api.post("/api/reports/families/task/preview", json={})
        assert answer.status_code == 200, answer.text
        sections = {s["title"]: s for s in answer.json()["sections"]}
        assert sorted(r["id"] for r in sections["Tasks"]["rows"]) == ["t-open", "t-yard"]
        assert sections["Tasks"]["row_count"] == 2   # the count the download would hold, not the barn's
    on_mongo(scenario, REMOVED)


@pytest.mark.parametrize("collection,field", [("horses", "id"), ("horse_provider_assignments", "horse_id"),
                                              ("service_requests", "horse_id"), ("tasks", "linked_horse_ids")])
def test_the_fence_is_in_the_query_on_the_field_each_source_names_a_horse_by(on_mongo, collection, field):
    async def scenario(db, api):
        query = {"barn_id": BARN, "archived_at": {"$exists": False}}
        fenced = await rx.horse_fence_scoped(db, REMOVED, collection, dict(query), BARN)
        assert fenced == {**query, field: {"$nin": ["h_fenced"]}}
        assert await rx.horse_fence_scoped(db, OTHER, collection, dict(query), BARN) == query   # unchanged
    on_mongo(scenario, REMOVED)


@pytest.mark.parametrize("collection", ["invoices", "provider_invoices", "expenses", "service_providers", "staff_shifts",
                                        "inventory", "equipment_items", "document_requests", "digital_forms",
                                        "health_reminders"])
def test_the_other_sources_are_left_as_they_are(on_mongo, collection):
    async def scenario(db, api):
        query = {"barn_id": BARN, "archived_at": {"$exists": False}}
        assert await rx.horse_fence_scoped(db, REMOVED, collection, dict(query), BARN) == query
    on_mongo(scenario, REMOVED)


def test_a_query_that_already_names_the_field_keeps_its_own_condition_and_the_fence(on_mongo):
    async def scenario(db, api):
        query = {"barn_id": BARN, "horse_id": "h_open"}
        fenced = await rx.horse_fence_scoped(db, REMOVED, "service_requests", dict(query), BARN)
        assert fenced == {"$and": [query, {"horse_id": {"$nin": ["h_fenced"]}}]}
        assert sorted(r["id"] for r in await db.service_requests.find(fenced).to_list(None)) == ["sr-open"]
    on_mongo(scenario, REMOVED)


def test_a_fenced_horse_that_moved_away_keeps_its_rows_here_out_of_the_export(on_mongo):
    # fenced_horse_ids reads every barn: a horse that left keeps its old rows here, and those stay fenced too.
    async def scenario(db, api):
        await db.horses.insert_one({"id": "h_moved", "barn_id": "barn-elsewhere", "name": "Moved", "owner_id": "owner-3",
                                    "removed_custodian_user_ids": [REMOVED["id"]], "created_at": STAMP})
        await db.service_requests.insert_one({"id": "sr-moved", "barn_id": BARN, "horse_id": "h_moved",
                                              "provider_id": "sp-1", "category": "vet", "status": "new",
                                              "created_at": STAMP})
        assert (await exported(api, "provider"))["Service requests"] == ["sr-open"]
    on_mongo(scenario, REMOVED)

