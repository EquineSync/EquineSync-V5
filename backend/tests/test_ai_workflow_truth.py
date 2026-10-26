"""FF-38-R012 per-item outcomes and FF-38-R014 removed-source readability.

Real local Mongo (INPUT_RECOVERY_TEST_MONGO_URL), synthetic extractor.
"""
import asyncio
from copy import deepcopy
from datetime import datetime, timezone

from core.ai_workflows import Coordinator
from test_ai_workflow_coordinator import Harness


def test_stopped_plan_accounts_for_every_planned_item(monkeypatch):
    async def run():
        async with Harness() as h:
            await h.create()
            await h.generate()
            await h.review()
            body = h.selection(h.w["units"])
            assert len(body["items"]) == 3
            original = Coordinator.write_unit

            async def write(self, w, u, job, sha, command, user, session):
                result = await original(self, w, u, job, sha, command, user, session)
                if u["id"] == body["items"][0]["unit_id"]:
                    w["units"][1]["version"] = "f" * 64  # B's basis changes before its claim.
                return result

            monkeypatch.setattr(Coordinator, "write_unit", write)
            result = await h.cmd("confirm", body, "partial_confirm_all")
            command = result["command"]
            assert command["state"] == "partial"
            assert [(o["unit_id"], o["state"]) for o in command["outcomes"]] == [
                (body["items"][0]["unit_id"], "completed"),
                (body["items"][1]["unit_id"], "conflict"),
                (body["items"][2]["unit_id"], "not_started"),
            ]
            assert command["outcomes"][2]["official_records_written"] is False
            assert [u["state"] for u in h.w["units"]] == ["completed", "conflict", "reviewed"]
            assert await h.db.inventory.count_documents({}) == 1
            # The exact receipt replays unchanged; C can be confirmed on its own.
            assert (await h.cmd("confirm", body, "partial_confirm_all"))["command"] == command
            monkeypatch.setattr(Coordinator, "write_unit", original)
            later = await h.cmd("confirm", h.selection([h.w["units"][2]]), "confirm_c_only")
            assert later["command"]["state"] == "completed"
            assert await h.db.inventory.count_documents({}) == 2

    asyncio.run(run())


async def _remove(h, collection, query):
    await h.db[collection].update_one(query, {"$set": {"deleted_at": datetime.now(timezone.utc).isoformat()}})


def _check_hidden(h):
    source = h.w["sources"][0]
    assert source["job"] is None
    for unit in h.w["units"]:
        assert unit["fields"] is None and unit["source_removed"] is True
        assert unit["capabilities"]["can_review"] is False and unit["capabilities"]["can_confirm"] is False
    assert "Item 0" not in str(h.w["units"])


def test_removed_output_is_not_readable_or_saveable_through_the_workflow():
    async def run():
        async with Harness() as h:
            await h.create()
            await h.generate()
            await h.review()
            body = h.selection(h.w["units"][:1])
            job_id = h.w["units"][0]["job_id"]
            await _remove(h, "ai_draft_jobs", {"id": job_id})
            await h.refresh()
            assert h.w["sources"][0]["output_removed"] is True
            _check_hidden(h)
            refused = await h.cmd("confirm", body, "confirm_after_removal")
            assert refused["command"]["state"] == "rejected"
            assert await h.db.inventory.count_documents({}) == 0

    asyncio.run(run())


def test_removed_source_document_hides_values_and_refuses_save():
    async def run():
        async with Harness() as h:
            await h.create()
            await h.generate()
            await h.review()
            body = h.selection(h.w["units"][:1])
            job = await h.db.ai_draft_jobs.find_one({"id": h.w["units"][0]["job_id"]})
            await _remove(h, "ai_draft_sources", {"id": job["source_id"]})
            await h.refresh()
            for unit in h.w["units"]:
                assert unit["fields"] is None and unit["source_removed"] is True
            refused = await h.cmd("confirm", body, "confirm_after_source_removal")
            assert refused["command"]["state"] == "rejected"
            assert await h.db.inventory.count_documents({}) == 0

    asyncio.run(run())


def test_completed_receipt_survives_later_removal_without_its_values():
    async def run():
        async with Harness() as h:
            await h.create()
            await h.generate()
            await h.review()
            done = await h.cmd("confirm", h.selection(h.w["units"][:1]), "confirm_before_removal")
            assert done["command"]["state"] == "completed"
            receipt = deepcopy(h.w["units"][0]["receipt"])
            await _remove(h, "ai_draft_jobs", {"id": h.w["units"][0]["job_id"]})
            await h.refresh()
            unit = h.w["units"][0]
            assert unit["state"] == "completed" and unit["receipt"] == receipt and unit["fields"] is None
            assert await h.db.inventory.count_documents({}) == 1

    asyncio.run(run())
