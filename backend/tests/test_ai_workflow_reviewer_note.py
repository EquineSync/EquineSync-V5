"""A workflow confirmation's reviewer note is kept only as its presence, hash and length, as the plain route's
official save keeps it: the raw text, which may name anyone, is never stored in the command or the saved record
(AI group follow-up from the review of #852, 1 Nov 2026). Real coordinator transactions on a per-test Mongo."""
import asyncio
import hashlib

from test_ai_workflow_coordinator import Harness
from _name_withholding_helpers import assert_name_withheld

NOTE = "  Checked against the feed room shelf with Mia Lowe.  "


def test_a_workflow_reviewer_note_is_stored_only_as_its_hash():
    async def run():
        async with Harness() as h:
            await h.create()
            await h.generate()
            await h.review()
            selection = {**h.selection(), "reviewer_note": NOTE}
            confirmed = await h.cmd("confirm", selection, "confirm_with_note_1")
            assert confirmed["command"]["state"] == "completed"
            # The identical request replays its receipt: the request hash still covers the note.
            replayed = await h.cmd("confirm", selection, "confirm_with_note_1")
            assert replayed["command"]["request_sha256"] == confirmed["command"]["request_sha256"]
            assert replayed["command"]["state"] == "completed"
            commands = await h.db.ai_workflow_commands.find({}).to_list(None)
            assert commands and all("reviewer_note" not in c for c in commands)
            assert_name_withheld("Mia", commands, "ai_workflow_commands")
            confirm = next(c for c in commands if c["action"] == "confirm")
            assert confirm["reviewer_note_metadata"] == {"reviewer_note_present": True,
                                                         "reviewer_note_sha256": hashlib.sha256(NOTE.strip().encode()).hexdigest(),
                                                         "reviewer_note_length": len(NOTE.strip())}
            saved = await h.db.inventory.find({}).to_list(None)
            assert saved; assert_name_withheld("Mia", saved, "inventory")
            for row in saved:
                assert row["reviewer_note_present"] is True and row["reviewer_note_length"] == len(NOTE.strip())
                assert row["reviewer_note_sha256"] == hashlib.sha256(NOTE.strip().encode()).hexdigest()
    asyncio.run(run())


def test_no_note_is_recorded_as_absent():
    async def run():
        async with Harness() as h:
            await h.create()
            await h.generate()
            await h.review()
            await h.cmd("confirm", h.selection())
            confirm = await h.db.ai_workflow_commands.find_one({"action": "confirm"})
            assert confirm["reviewer_note_metadata"] == {"reviewer_note_present": False, "reviewer_note_sha256": None,
                                                         "reviewer_note_length": 0}
            for row in await h.db.inventory.find({}).to_list(None):
                assert row["reviewer_note_present"] is False and row["reviewer_note_sha256"] is None
    asyncio.run(run())
