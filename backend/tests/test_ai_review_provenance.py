"""FF-38-R003/R005/R006 behind AI_FEATURES=review_provenance.

Real local Mongo (INPUT_RECOVERY_TEST_MONGO_URL), synthetic extractor.
"""
import asyncio
from copy import deepcopy
from unittest.mock import patch

from test_ai_workflow_coordinator import Harness

ON = {"AI_FEATURES": "review_provenance"}


def reviewed(row, **fields):
    return {**row, "fields": {**row["fields"], **fields}}


def test_observed_inventory_starts_unknown_and_keeps_its_provenance():
    async def run():
        with patch.dict("os.environ", ON):
            async with Harness() as h:
                await h.create(source_type="photo_inventory")
                await h.generate()
                for unit in h.w["units"]:
                    assert unit["fields"]["quantity"] is None and unit["fields"]["storage_location"] is None
                    assert unit["provenance"]["basis"] == "ai_inferred"
                    assert unit["provenance"]["source_type"] == "photo_inventory"
                    assert unit["provenance"]["draft_generated_at"]
                    assert unit["provenance"]["quantity_started_unknown"] is True
                # The observation itself stays readable on the source output.
                observed = h.w["sources"][0]["job"]["draft_result"]["draft_inventory_candidates"]
                assert [c["quantity"] for c in observed] == [1, 2, 3]

    asyncio.run(run())


def test_switch_off_keeps_existing_candidate_fields_and_records():
    async def run():
        with patch.dict("os.environ", {"AI_FEATURES": ""}):
            async with Harness() as h:
                await h.create(source_type="photo_inventory")
                await h.generate()
                assert [u["fields"]["quantity"] for u in h.w["units"]] == [1, 2, 3]
                assert all("provenance" not in u and "clarifications" not in u for u in h.w["units"])
                await h.review([reviewed(h.w["units"][0], unit=None)])
                saved = await h.cmd("confirm", h.selection([h.w["units"][0]]), "confirm_off")
                assert saved["command"]["state"] == "completed"
                record = await h.db.inventory.find_one({})
                assert "ai_provenance" not in record and "quantity_basis" not in record

    asyncio.run(run())


def test_counted_quantity_needs_a_unit_before_save_and_record_keeps_provenance():
    async def run():
        with patch.dict("os.environ", ON):
            async with Harness() as h:
                await h.create(source_type="photo_inventory")
                await h.generate()
                unit = h.w["units"][0]
                await h.review([reviewed(unit, quantity=4, unit=None)])
                assert h.w["units"][0]["clarifications"] == [{"field": "unit", "reason": "A counted quantity needs its unit."}]
                assert h.w["units"][0]["capabilities"]["can_confirm"] is False
                refused = await h.cmd("confirm", h.selection([h.w["units"][0]]), "confirm_without_unit")
                assert refused["command"]["state"] == "rejected"
                assert await h.db.inventory.count_documents({}) == 0
                await h.review([reviewed(h.w["units"][0], quantity=4, unit="bags")])
                assert h.w["units"][0]["clarifications"] == []
                saved = await h.cmd("confirm", h.selection([h.w["units"][0]]), "confirm_with_unit")
                assert saved["command"]["state"] == "completed"
                record = await h.db.inventory.find_one({})
                assert record["quantity"] == 4 and record["unit"] == "bags"
                assert record["quantity_basis"] == "entered_in_review"
                assert record["ai_provenance"]["basis"] == "ai_inferred_human_reviewed"
                assert record["ai_provenance"]["source_type"] == "photo_inventory"
                assert record["ai_provenance"]["reviewed_by"] == h.user["id"]
                # An unknown quantity saves as unknown, never as zero.
                await h.review([reviewed(h.w["units"][1])])
                await h.cmd("confirm", h.selection([h.w["units"][1]]), "confirm_unknown")
                unknown = await h.db.inventory.find_one({"quantity_basis": "unknown"})
                assert unknown["quantity"] is None

    asyncio.run(run())


def test_work_ticket_is_planned_work_and_a_bad_date_asks_for_clarification():
    async def run():
        with patch.dict("os.environ", ON):
            async with Harness() as h:
                async def extract(**kwargs):
                    h.extractor.calls += 1
                    return {"draft_tasks": [{"title": "Fix paddock gate", "due_date": "next week",
                                             "source_reference": "voice note at 0:42", "confidence": 0.9}]}
                h.extractor.extract = extract
                await h.create(source_type="training_note")
                await h.generate()
                unit = h.w["units"][0]
                assert unit["lane"] == "work_task_repair"
                assert unit["provenance"]["source_reference"] == "voice note at 0:42"
                await h.review([unit])
                assert h.w["units"][0]["clarifications"][0]["field"] == "due_date"
                refused = await h.cmd("confirm", h.selection([h.w["units"][0]]), "confirm_bad_date")
                assert refused["command"]["state"] == "rejected"
                await h.review([reviewed(h.w["units"][0], due_date="2026-11-03")])
                saved = await h.cmd("confirm", h.selection([h.w["units"][0]]), "confirm_good_date")
                assert saved["command"]["state"] == "completed"
                ticket = await h.db.ai_work_repair_tickets.find_one({})
                assert ticket["status"] == "open" and ticket["work_timing"] == "planned"
                assert ticket["performance_recorded"] is False
                assert ticket["ai_provenance"]["source_reference"] == "voice note at 0:42"
                listed = (await h.http.get("/api/ai/draft-jobs/official-records", params={"lane": "work_task_repair"})).json()
                row = next(r for r in listed["records"] if r["id"] == ticket["id"])
                assert (row["work_timing"], row["performance_recorded"]) == ("planned", False)  # readable for a smoke

    asyncio.run(run())


def test_untyped_model_due_date_asks_for_clarification_instead_of_failing():
    async def run():
        with patch.dict("os.environ", ON):
            async with Harness() as h:
                async def extract(**kwargs):
                    return {"draft_tasks": [{"title": "Gate", "due_date": 20261103}, {"title": "Fence", "due_date": ["soon"]}]}
                h.extractor.extract = extract
                await h.create(source_type="training_note")
                await h.generate()  # projection must not fail on untyped model values
                assert all(u["clarifications"][0]["field"] == "due_date" for u in h.w["units"])
                assert (await h.refresh())["id"]

    asyncio.run(run())


def test_quantity_basis_says_only_what_the_server_knows():
    async def run():
        async with Harness() as h:
            # A unit created before the switch keeps its model quantity.
            await h.create(source_type="photo_inventory")
            with patch.dict("os.environ", {"AI_FEATURES": ""}):
                await h.generate()
            with patch.dict("os.environ", ON):
                await h.review([reviewed(h.w["units"][0], unit="bags")])
                await h.cmd("confirm", h.selection([h.w["units"][0]]), "confirm_pre_switch")
                assert (await h.db.inventory.find_one({}))["quantity_basis"] == "not_tracked"

    async def voice():
        with patch.dict("os.environ", ON):
            async with Harness() as h:
                await h.create(source_type="voice_transcript")
                await h.generate()
                unit = h.w["units"][0]
                assert unit["lane"] == "inventory_supply" and unit["fields"]["quantity"] == 1
                assert unit["provenance"]["quantity_started_unknown"] is False
                await h.review([reviewed(unit, unit="bags")])
                await h.cmd("confirm", h.selection([h.w["units"][0]]), "confirm_voice")
                assert (await h.db.inventory.find_one({}))["quantity_basis"] == "ai_proposed_reviewed"

    asyncio.run(run())
    asyncio.run(voice())


def test_removed_source_drops_provenance_and_clarifications_too():
    from datetime import datetime, timezone

    async def run():
        with patch.dict("os.environ", ON):
            async with Harness() as h:
                await h.create(source_type="photo_inventory")
                await h.generate()
                await h.review([reviewed(h.w["units"][0], quantity=4, unit=None)])
                await h.db.ai_draft_jobs.update_one({"id": h.w["units"][0]["job_id"]},
                    {"$set": {"deleted_at": datetime.now(timezone.utc).isoformat()}})
                await h.refresh()
                for unit in h.w["units"]:
                    assert unit["source_removed"] and "provenance" not in unit and "clarifications" not in unit

    asyncio.run(run())
