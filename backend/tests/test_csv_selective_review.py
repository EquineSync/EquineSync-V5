"""Selected CSV row effects through real routes and isolated Mongo.

The authenticated dependency is synthetic. This is not normal-login/browser
acceptance, and all databases are unique loopback-only test namespaces.
"""
import asyncio
import httpx
import pytest

from core import audit, csv_import_receipts as receipts, onboarding_commands as commands
from test_onboarding_recovery_commands import run_db, setup_app, actor, body

TEXT = "name,barn_name,breed\nA2 New Aster,Aster,Quarter Horse\nA2 Existing Juniper,Juniper,Thoroughbred\n,Missing,Arabian"


@pytest.fixture(autouse=True)
def local_audit_only(monkeypatch):
    async def noop(**kwargs):
        return None
    monkeypatch.setattr(audit, "record", noop)


async def preview(client, text=TEXT, **extra):
    response = await client.post("/onboarding/csv-preview", json={"kind": "horses", "csv_text": text, **extra})
    assert response.status_code == 200, response.text
    return response.json()


def selected_request(plan, indexes, request_id="a2-select-0001"):
    data = {"kind": "horses", "rows": plan["rows"], "reviewed": True, "selected_indexes": indexes}
    if plan.get("retry_batch_id"):
        data.update(retry_batch_id=plan["retry_batch_id"], retry_indexes=plan["retry_indexes"])
    return body(data, request_id, plan["source_version"])


async def seed(db, user):
    await db.horses.insert_one({"id": "existing-horse", "barn_id": user["barn_id"], "name": "A2 Existing Juniper", "breed": "Original"})


@pytest.mark.requires_mongo
def test_mixed_review_commits_only_selected_new_row_and_replay_preserves_later_edit(_require_mongo):
    async def check(db):
        user = actor(); await seed(db, user)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=setup_app(db, user)), base_url="http://test") as client:
            plan = await preview(client)
            assert [r["status"] for r in plan["row_reviews"]] == ["ready", "warning", "error"]
            request = selected_request(plan, [0])
            response = await client.post("/onboarding/commands/csv-horses", json=request)
            assert response.status_code == 200, response.text
            result = response.json()["result"]
            assert (result["created"], result["skipped"], result["errors"]) == (1, 1, 1)
            batch = await client.get("/onboarding/csv-results/horses/" + result["batch_id"])
            assert batch.json()["selected_indexes"] == [0]
            assert batch.json()["source_count"] == 3
            assert [r["state"] for r in batch.json()["rows"]] == ["created", "skipped", "error"]
            assert [r["selected"] for r in batch.json()["rows"]] == [True, False, False]
            created = await db.horses.find_one({"name": "A2 New Aster"})
            changed = await client.patch("/horses/" + created["id"], json={"breed": "Later user edit"})
            assert changed.status_code == 200, changed.text
            replay = await client.post("/onboarding/commands/csv-horses", json=request)
            assert replay.json() == response.json()
            read = await client.get("/onboarding/receipts/csv-horses/" + request["request_id"])
            assert read.json() == response.json()
            # Even a separately submitted exact batch finds its existing effect receipt.
            again = await client.post("/onboarding/commands/csv-horses", json={**request, "request_id": "a2-second-command"})
            assert again.status_code == 200 and again.json()["result"] == result, again.text
            assert await db.horses.count_documents({}) == 2
            assert (await db.horses.find_one({"id": created["id"]}))["breed"] == "Later user edit"
            assert (await db.horses.find_one({"id": "existing-horse"}))["breed"] == "Original"
    run_db(check)


@pytest.mark.requires_mongo
@pytest.mark.parametrize("indexes", [None, [], [-1], [3], [0, 0], [True], ["0"], [1], [2]])
def test_invalid_or_nonready_selection_has_no_command_or_batch_effect(_require_mongo, indexes):
    async def check(db):
        user = actor(); await seed(db, user)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=setup_app(db, user)), base_url="http://test") as client:
            response = await client.post("/onboarding/commands/csv-horses", json=selected_request(await preview(client), indexes))
            assert response.status_code in {409, 422}, response.text
            assert response.json()["detail"]["code"] == "onboarding_command_rejected"
            assert await db[commands.COLLECTION].count_documents({}) == 0
            assert await db[receipts.BATCHES].count_documents({}) == 0
            assert await db.horses.count_documents({}) == 1
    run_db(check)


@pytest.mark.requires_mongo
def test_unselected_ready_row_stays_untouched_changed_selection_conflicts_and_retry_keeps_original_index(_require_mongo):
    async def check(db):
        user = actor()
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=setup_app(db, user)), base_url="http://test") as client:
            text = "name\nA2 First\nA2 Second"
            plan = await preview(client, text)
            request = selected_request(plan, [0])
            first = await client.post("/onboarding/commands/csv-horses", json=request)
            assert first.status_code == 200, first.text
            batch_id = first.json()["result"]["batch_id"]
            rows = (await client.get("/onboarding/csv-results/horses/" + batch_id)).json()
            assert rows["not_started"] == 1 and rows["rows"][1]["selected"] is False
            assert await db.horses.find_one({"name": "A2 Second"}) is None
            changed = await client.post("/onboarding/commands/csv-horses", json=selected_request(plan, [1]))
            assert changed.status_code == 409 and changed.json()["detail"]["code"] == "onboarding_command_mismatch"
            first_horse = await db.horses.find_one({"name": "A2 First"})
            assert (await client.patch("/horses/" + first_horse["id"], json={"name": "A2 Renamed After Import"})).status_code == 200
            new_selection = await client.post("/onboarding/commands/csv-horses", json=selected_request(plan, [0, 1], "a2-changed-new-command"))
            assert new_selection.status_code == 409 and new_selection.json()["detail"]["code"] == "onboarding_command_rejected"
            assert await db[commands.COLLECTION].count_documents({"request_id": "a2-changed-new-command"}) == 0
            assert await db.horses.count_documents({}) == 1
            retry_plan = await preview(client, text, retry_batch_id=batch_id)
            assert retry_plan["retry_indexes"] == [1]
            assert retry_plan["source_indexes"] == [1]
            retry = await client.post("/onboarding/commands/csv-horses", json=selected_request(retry_plan, [0], "a2-retry-0001"))
            assert retry.status_code == 200, retry.text
            retried = (await client.get("/onboarding/csv-results/horses/" + retry.json()["result"]["batch_id"])).json()
            assert retried["source_indexes"] == [1] and retried["source_count"] == 2
            assert await db.horses.count_documents({}) == 2
    run_db(check)


@pytest.mark.requires_mongo
def test_selected_preview_is_rechecked_and_scoped_receipts_do_not_cross_tenant(_require_mongo):
    async def check(db):
        user = actor()
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=setup_app(db, user)), base_url="http://test") as client:
            plan = await preview(client, "name\nA2 Concurrent")
            request = selected_request(plan, [0])
            await db.horses.insert_one({"id": "arrived-after-preview", "barn_id": user["barn_id"], "name": "A2 Concurrent"})
            stale = await client.post("/onboarding/commands/csv-horses", json=request)
            assert stale.status_code == 409, stale.text
            assert await db[commands.COLLECTION].count_documents({}) == 0
            plan = await preview(client, "name\nA2 Scoped")
            request = selected_request(plan, [0], "a2-scoped-0001")
            saved = await client.post("/onboarding/commands/csv-horses", json=request)
            assert saved.status_code == 200, saved.text
            batch_id = saved.json()["result"]["batch_id"]
            user["barn_id"] = "other-barn"
            assert (await client.get("/onboarding/csv-results/horses/" + batch_id)).status_code == 404
            assert (await client.get("/onboarding/receipts/csv-horses/a2-scoped-0001")).status_code == 404
            user.update(barn_id="setup-barn", role="horse_owner")
            assert (await client.post("/onboarding/commands/csv-horses", json=request)).status_code == 403
            assert (await client.get("/onboarding/receipts/csv-horses/a2-scoped-0001")).status_code == 403
            assert await db.horses.count_documents({}) == 2
    run_db(check)


@pytest.mark.requires_mongo
def test_legacy_all_rows_request_and_exact_receipt_shape_remain_compatible(_require_mongo):
    async def check(db):
        user = actor(); await seed(db, user)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=setup_app(db, user)), base_url="http://test") as client:
            plan = await preview(client)
            request = body({"kind": "horses", "rows": plan["rows"], "reviewed": True}, "legacy-rows-0001", plan["source_version"])
            saved = await client.post("/onboarding/commands/csv-horses", json=request)
            assert saved.status_code == 200, saved.text
            assert (await client.post("/onboarding/commands/csv-horses", json=request)).json() == saved.json()
            batch = (await client.get("/onboarding/csv-results/horses/" + saved.json()["result"]["batch_id"])).json()
            assert "selected_indexes" not in batch and all("selected" not in r for r in batch["rows"])
            assert [r["state"] for r in batch["rows"]] == ["created", "skipped", "error"]
            assert await db.horses.count_documents({}) == 2
    run_db(check)


@pytest.mark.requires_mongo
def test_same_request_concurrency_and_changed_selection_never_create_two_effects(_require_mongo):
    async def check(db):
        user = actor()
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=setup_app(db, user)), base_url="http://test") as client:
            plan = await preview(client, "name\nA2 Concurrent First\nA2 Concurrent Second")
            request = selected_request(plan, [0], "a2-concurrent-0001")
            replies = await asyncio.gather(*[client.post("/onboarding/commands/csv-horses", json=request) for _ in range(2)])
            assert all(r.status_code == 200 for r in replies), [r.text for r in replies]
            receipt = await client.get("/onboarding/receipts/csv-horses/a2-concurrent-0001")
            assert receipt.json()["state"] == "completed" and receipt.json()["result"]["created"] == 1
            assert (await client.post("/onboarding/commands/csv-horses", json=selected_request(plan, [1], "a2-concurrent-0001"))).status_code == 409
            assert await db.horses.count_documents({}) == 1
            assert await db[receipts.BATCHES].count_documents({}) == 1
    run_db(check)


@pytest.mark.requires_mongo
def test_selected_row_lost_insert_ack_reconciles_and_does_not_repeat_effect(_require_mongo):
    async def check(db):
        calls = []
        class Horses:
            def __getattr__(self, name): return getattr(db.horses, name)
            async def insert_one(self, doc):
                calls.append(doc["id"])
                await db.horses.insert_one(doc)
                raise RuntimeError("Synthetic lost acknowledgement after durable insert")
        class Wrapped:
            def __getitem__(self, name): return Horses() if name == "horses" else db[name]
            def __getattr__(self, name): return self[name]
        user = actor()
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=setup_app(Wrapped(), user)), base_url="http://test") as client:
            plan = await preview(client, "name\nA2 Lost Ack\nA2 Untouched")
            request = selected_request(plan, [0], "a2-lost-ack-0001")
            first = await client.post("/onboarding/commands/csv-horses", json=request)
            assert first.status_code == 200, first.text
            assert first.json()["result"]["created"] == 1
            assert first.json()["result"]["not_started"] == 1
            assert (await client.post("/onboarding/commands/csv-horses", json=request)).json() == first.json()
            assert len(calls) == 1 and await db.horses.count_documents({}) == 1
            assert await db.horses.find_one({"name": "A2 Untouched"}) is None
    run_db(check)


@pytest.mark.requires_mongo
def test_changed_original_rows_cannot_reuse_review_version_or_bypass_selected_validation(_require_mongo):
    async def check(db):
        user = actor()
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=setup_app(db, user)), base_url="http://test") as client:
            plan = await preview(client, "name\nA2 Original")
            request = selected_request(plan, [0])
            request["data"]["rows"] = [{"name": "A2 Changed"}]
            rejected = await client.post("/onboarding/commands/csv-horses", json=request)
            assert rejected.status_code == 409 and rejected.json()["detail"]["code"] == "onboarding_command_rejected"
            legacy_direct = await client.post("/onboarding/csv-commit", json={"kind": "horses", "rows": [{"name": ""}], "reviewed": True, "selected_indexes": [0]})
            assert legacy_direct.status_code == 409
            assert await db[commands.COLLECTION].count_documents({}) == 0
            assert await db[receipts.BATCHES].count_documents({}) == 0
            assert await db.horses.count_documents({}) == 0
    run_db(check)


@pytest.mark.requires_mongo
def test_concurrent_different_selections_cannot_acknowledge_the_winning_batch_as_the_loser(_require_mongo):
    async def check(db):
        arrivals = 0
        ready = asyncio.Event()
        class Batches:
            def __getattr__(self, name): return getattr(db[receipts.BATCHES], name)
            async def insert_one(self, doc):
                nonlocal arrivals
                arrivals += 1
                if arrivals == 2: ready.set()
                await asyncio.wait_for(ready.wait(), timeout=3)
                return await db[receipts.BATCHES].insert_one(doc)
        class Wrapped:
            def __getitem__(self, name): return Batches() if name == receipts.BATCHES else db[name]
            def __getattr__(self, name): return self[name]
        user = actor()
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=setup_app(Wrapped(), user)), base_url="http://test") as client:
            plan = await preview(client, "name\nA2 Racing First\nA2 Racing Second")
            requests = [selected_request(plan, [index], "a2-racing-" + str(index)) for index in range(2)]
            replies = await asyncio.gather(*[client.post("/onboarding/commands/csv-horses", json=request) for request in requests])
            assert sorted(r.status_code for r in replies) == [200, 409], [r.text for r in replies]
            loser = next(i for i, response in enumerate(replies) if response.status_code == 409)
            request_id = requests[loser]["request_id"]
            receipt = await client.get("/onboarding/receipts/csv-horses/" + request_id)
            assert receipt.json()["state"] == "pending" and "result" not in receipt.json()
            assert (await client.get("/onboarding/csv-command-results/horses/" + request_id)).status_code == 409
            replay = await client.post("/onboarding/commands/csv-horses", json=requests[loser])
            assert replay.json()["state"] == "pending" and "result" not in replay.json()
            assert await db.horses.count_documents({}) == 1
            assert await db[receipts.BATCHES].count_documents({}) == 1
            assert await db[commands.COLLECTION].count_documents({"state": "completed"}) == 1
    run_db(check)
