"""A free period's read-only refusal inside an AI workflow's confirmation (CodeRabbit's two Minors on #2089, carried to
PR C).

- The free period ends between a unit's validation and its official save's own recheck: the refusal left the
  confirmation ``running`` and its unit ``pending``, and the same request sent again did not resume it. The recheck runs
  before anything is written, so the refusal now settles the command as rejected, as a refusal at validation does.
- A late free-period refusal (one raised inside the command, at claim or at the save) answered 200 with a generic
  ``error_code``. It now answers as every other write in a read-only workspace does: 403, its words, and its code in
  ``X-Refusal-Code``; the stored receipt keeps that code and says no official record was written.

The coordinator's own harness (tests/test_ai_workflow_coordinator.py): real routes and transactions over a per-test
MongoDB database.
"""
from __future__ import annotations

import asyncio
import uuid

from core import ai_workflows
from core import paywall_gate as gate
from core.ai_workflows import Coordinator
from test_ai_workflow_coordinator import Harness


def _ends_after(monkeypatch, *, validations):
    """The free period ends once ``validations`` unit validations have run: every later check of an official save's
    lane is refused with the free period's 403, as core/tenancy.require_active_facility_to_write refuses it."""
    seen = {"validations": 0}
    real_validate, real_actor = Coordinator.validate_unit, ai_workflows.current_actor

    async def validate_unit(self, w, u, user, session):
        result = await real_validate(self, w, u, user, session)
        seen["validations"] += 1
        return result

    async def current_actor(db, user, *, lane=None, **kwargs):
        if lane and seen["validations"] >= validations:
            raise gate.free_period_read_only_refusal()
        return await real_actor(db, user, lane=lane, **kwargs)

    monkeypatch.setattr(Coordinator, "validate_unit", validate_unit)
    monkeypatch.setattr(ai_workflows, "current_actor", current_actor)


async def _confirm(h, key, payload=None):
    payload = payload or h.selection(h.w["units"][:1])
    return await h.http.post("/api/ai/workflows/" + h.w["id"] + "/commands",
                             json={"request_id": key, "action": "confirm", "payload": payload})


def _refused(answer):
    """The free period's refusal, with the receipt beside its words (the independent review of PR C: without it the
    panel read a known rejection as an unknown outcome and kept the attempt held)."""
    assert answer.status_code == 403, answer.text
    assert answer.headers.get(gate.REFUSAL_CODE_HEADER) == gate.FREE_PERIOD_READ_ONLY, dict(answer.headers)
    assert answer.headers.get("cache-control") == "no-store, private", dict(answer.headers)
    body = answer.json()
    assert body["detail"] == gate.FREE_PERIOD_READ_ONLY_DETAIL
    assert (body["command"]["state"], body["command"]["error_code"]) == ("rejected", gate.FREE_PERIOD_READ_ONLY), body
    assert body["workflow"]["id"], body


def test_a_free_period_that_ends_before_the_saves_recheck_settles_the_confirmation(monkeypatch):
    async def run():
        async with Harness() as h:
            await h.create()
            await h.generate()
            await h.review()
            # The claim validates the unit (1), then the save validates it again (2); the period ends just after, so
            # only the save's own recheck sees it.
            _ends_after(monkeypatch, validations=2)
            key, payload = "confirm_" + uuid.uuid4().hex, h.selection(h.w["units"][:1])
            _refused(await _confirm(h, key, payload))
            receipt = await h.db[ai_workflows.COMMANDS].find_one({"request_id": key})
            assert receipt["state"] == "rejected", receipt["state"]   # settled, not left running
            assert receipt["error_code"] == gate.FREE_PERIOD_READ_ONLY
            assert [(o["state"], o["official_records_written"]) for o in receipt["outcomes"]] == [("conflict", False)]
            unit = (await h.refresh())["units"][0]
            assert unit["state"] == "conflict", unit["state"]           # not left pending
            assert await h.db.inventory.count_documents({}) == 0
            # The same request sent again answers its stored receipt, as any replay does: by then the workspace may
            # be paid for, so it is not told again that it is read-only (the independent review of PR C).
            again = await _confirm(h, key, payload)
            assert again.status_code == 200, again.text
            assert (again.json()["command"]["state"], again.json()["command"]["error_code"]) == (
                "rejected", gate.FREE_PERIOD_READ_ONLY)
    asyncio.run(run())


def test_a_free_period_that_has_ended_at_the_claim_answers_its_403_and_code(monkeypatch):
    async def run():
        async with Harness() as h:
            await h.create()
            await h.generate()
            await h.review()
            _ends_after(monkeypatch, validations=0)
            key = "confirm_" + uuid.uuid4().hex
            _refused(await _confirm(h, key))
            receipt = await h.db[ai_workflows.COMMANDS].find_one({"request_id": key})
            assert (receipt["state"], receipt["error_code"], receipt["outcomes"]) == (
                "rejected", gate.FREE_PERIOD_READ_ONLY, [])
            assert (await h.refresh())["units"][0]["state"] == "reviewed"   # untouched: confirm it once paid
            assert await h.db.inventory.count_documents({}) == 0
    asyncio.run(run())


def test_another_refusal_at_the_claim_still_answers_its_receipt(monkeypatch):
    """Only the free period's refusal answers 403: another refusal of the claim is a negative receipt, as before."""
    async def run():
        async with Harness() as h:
            await h.create()
            await h.generate()
            await h.review()
            real_actor = ai_workflows.current_actor

            async def current_actor(db, user, *, lane=None, **kwargs):
                if lane:
                    ai_workflows.fail("workflow_role_denied", "Not allowed.", 403)
                return await real_actor(db, user, lane=lane, **kwargs)
            monkeypatch.setattr(ai_workflows, "current_actor", current_actor)
            answer = await _confirm(h, "confirm_" + uuid.uuid4().hex)
            assert answer.status_code == 200, answer.text
            assert (answer.json()["command"]["state"], answer.json()["command"]["error_code"]) == (
                "rejected", "workflow_role_denied")
    asyncio.run(run())
