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
                    assert unit["provenance"]["source_as_of"]
                # The observation itself stays readable on the source output.
                observed = h.w["sources"][0]["job"]["draft_result"]["draft_inventory_candidates"]
                assert [c["quantity"] for c in observed] == [1, 2, 3]

    asyncio.run(run())


def test_switch_off_keeps_existing_candidate_fields():
    async def run():
        with patch.dict("os.environ", {"AI_FEATURES": ""}):
            async with Harness() as h:
                await h.create(source_type="photo_inventory")
                await h.generate()
                assert [u["fields"]["quantity"] for u in h.w["units"]] == [1, 2, 3]
                assert "provenance" not in h.w["units"][0]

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
                assert record["quantity_basis"] == "reviewer_confirmed"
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

    asyncio.run(run())
