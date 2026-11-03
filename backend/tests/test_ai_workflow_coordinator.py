"""Actual coordinator routes/transactions with per-test UUID Mongo and simulated extraction."""

import asyncio
from copy import deepcopy
import os
import uuid
import pytest
import httpx
from fastapi import FastAPI, HTTPException
from motor.motor_asyncio import AsyncIOMotorClient
from routes.ai_assistant import build_router, _output_version
from core.ai_workflows import Coordinator, COMMANDS, WORKFLOWS, CLEANUP
from core.ai_workflow_cleanup import run_pass
from services.ai_draft_extractor import AIProviderOutcomeUnknown


class Extractor:
    def __init__(self, count=3):
        self.calls = 0
        self.count = count
        self.entered = None
        self.release = None
        self.unknown = False

    async def extract(self, **kwargs):
        self.calls += 1
        if self.entered:
            self.entered.set()
            await self.release.wait()
        if self.unknown:
            raise AIProviderOutcomeUnknown("responses_create")
        return {
            "draft_inventory_candidates": [
                {"item_name": f"Item {i}", "quantity": i + 1, "confidence": 0.9}
                for i in range(self.count)
            ]
        }


class Harness:
    async def __aenter__(self):
        self.client = AsyncIOMotorClient(
            os.environ["INPUT_RECOVERY_TEST_MONGO_URL"], serverSelectionTimeoutMS=3000
        )
        self.db = self.client["es_a4_coordinator_test_" + uuid.uuid4().hex]
        self.user = {
            "id": "author",
            "barn_id": "barn-a",
            "role": "barn_manager",
            "email_verified": True,
        }
        await self.db.users.insert_one(dict(self.user))
        await self.db.barns.insert_one({"id": "barn-a", "status": "active"})
        self.actor = dict(self.user)
        self.extractor = Extractor()

        async def current():
            return dict(self.actor)

        async def audit(**kw):
            return None

        self.app = FastAPI()
        self.app.include_router(
            build_router(
                db=self.db,
                get_current_user=current,
                extractor=self.extractor,
                audit_record=audit,
            ),
            prefix="/api",
        )
        self.http = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.app), base_url="http://local"
        )
        self.coordinator = Coordinator(self.db)
        return self

    async def __aexit__(self, *args):
        await self.http.aclose()
        await self.client.drop_database(self.db.name)
        self.client.close()

    async def create(self, count=1, source_type="photo_inventory"):
        r = await self.http.post(
            "/api/ai/workflows",
            json={
                "request_id": "create_request_1",
                "title": "Synthetic workflow",
                "sources": [
                    {
                        "client_id": f"s{i}",
                        "label": f"Source {i}",
                        "source_type": source_type,
                    }
                    for i in range(count)
                ],
            },
        )
        assert r.status_code == 201, r.text
        self.w = r.json()["workflow"]
        return r.json()

    async def cmd(self, action, payload, key=None):
        key = key or uuid.uuid4().hex
        r = await self.http.post(
            "/api/ai/workflows/" + self.w["id"] + "/commands",
            json={"request_id": key, "action": action, "payload": payload},
        )
        assert r.status_code == 200, r.text
        self.w = r.json()["workflow"]
        return r.json()

    async def refresh(self):
        r = await self.http.get("/api/ai/workflows/" + self.w["id"])
        assert r.status_code == 200, r.text
        self.w = r.json()["workflow"]
        return self.w

    async def generate(self, index=0, key=None):
        s = self.w["sources"][index]
        return await self.cmd(
            "generate",
            {
                "source_slot_id": s["id"],
                "expected_source_version": s["version"],
                "source_text": "Synthetic source list",
            },
            key,
        )

    async def review(self, units=None):
        return await self.cmd(
            "review_units",
            {
                "items": [
                    {
                        "unit_id": u["id"],
                        "expected_unit_version": u["version"],
                        "lane": u["lane"],
                        "fields": {**u["fields"], "review_status": "reviewed"},
                    }
                    for u in (units or self.w["units"])
                ]
            },
        )

    def selection(self, units=None):
        return {
            "items": [
                {
                    "unit_id": u["id"],
                    "expected_unit_version": u["version"],
                    "expected_output_version": u["output_version"],
                }
                for u in (units or self.w["units"])
            ]
        }


def test_selection_stale_zero_then_explicit_subset_and_replay():
    async def run():
        async with Harness() as h:
            await h.create()
            await h.generate()
            await h.review()
            selected = h.selection([h.w["units"][0], h.w["units"][2]])
            changed = deepcopy(h.w["units"][2])
            changed["fields"]["quantity"] = 9
            await h.review([changed])
            refused = await h.cmd("confirm", selected, "stale_group_1")
            assert refused["command"]["state"] == "rejected"
            assert await h.db.inventory.count_documents({}) == 0
            result = await h.cmd(
                "confirm", h.selection([h.w["units"][0]]), "fresh_subset_1"
            )
            assert result["command"]["state"] == "completed"
            original = deepcopy(result["command"])
            body = selected["items"][:1]
            assert await h.db.inventory.count_documents({}) == 1
            # Exact original body replays; later human edits remain unchanged.
            record = await h.db.inventory.find_one({})
            await h.db.inventory.update_one(
                {"_id": record["_id"]}, {"$set": {"name": "Later human edit"}}
            )
            replay = await h.cmd("confirm", {"items": body}, "fresh_subset_1")
            assert replay["command"] == original
            assert (await h.db.inventory.find_one({}))["name"] == "Later human edit"
            assert [u["state"] for u in h.w["units"]] == [
                "completed",
                "reviewed",
                "reviewed",
            ]
            assert (await h.http.get("/api/ai/draft-jobs")).json()["jobs"] == []

    asyncio.run(run())


def test_partial_conflict_after_a_receipt_replays_without_b(monkeypatch):
    async def run():
        async with Harness() as h:
            await h.create()
            await h.generate()
            await h.review()
            body = h.selection(h.w["units"][:2])
            original = Coordinator.write_unit

            async def write(self, w, u, job, sha, command, user, session):
                result = await original(self, w, u, job, sha, command, user, session)
                if u["id"] == body["items"][0]["unit_id"]:
                    # Same accepted plan, later B basis changes before its claim.
                    w["units"][1]["version"] = "f" * 64
                return result

            monkeypatch.setattr(Coordinator, "write_unit", write)
            result = await h.cmd("confirm", body, "partial_confirm_1")
            assert result["command"]["state"] == "partial"
            assert [o["state"] for o in result["command"]["outcomes"]] == [
                "completed",
                "conflict",
            ]
            receipt = deepcopy(result["command"])
            assert (await h.cmd("confirm", body, "partial_confirm_1"))[
                "command"
            ] == receipt
            assert await h.db.inventory.count_documents({}) == 1
            b = h.w["units"][1]
            await h.cmd(
                "cancel",
                {
                    "units": [
                        {"unit_id": b["id"], "expected_unit_version": b["version"]}
                    ]
                },
            )
            assert h.w["units"][1]["state"] == "cancelled"

    asyncio.run(run())


def test_restart_pending_command_does_not_resume_or_generate(monkeypatch):
    async def run():
        async with Harness() as h:
            await h.create()
            await h.generate()
            await h.review()
            body = h.selection()
            original = Coordinator.apply_plan

            async def interrupted(*args):
                return None

            monkeypatch.setattr(Coordinator, "apply_plan", interrupted)
            r = await h.cmd("confirm", body, "interrupted_confirm_1")
            assert r["command"]["state"] == "running"
            monkeypatch.setattr(Coordinator, "apply_plan", original)
            # New coordinator instance emulates restart; same request is read-only.
            r = await Coordinator(h.db).command(
                h.w["id"],
                {
                    "request_id": "interrupted_confirm_1",
                    "action": "confirm",
                    "payload": body,
                },
                None,
                h.user,
            )
            assert r["command"]["state"] == "running"
            assert await h.db.inventory.count_documents({}) == 0
            assert h.extractor.calls == 1

    asyncio.run(run())


def test_generation_cancel_race_late_output_never_actionable_and_unknown_held():
    async def run():
        async with Harness() as h:
            await h.create()
            h.extractor.entered = asyncio.Event()
            h.extractor.release = asyncio.Event()
            task = asyncio.create_task(h.generate(key="generation_running_1"))
            await asyncio.wait_for(h.extractor.entered.wait(), 5)
            await h.refresh()
            s = h.w["sources"][0]
            r = await h.cmd(
                "cancel",
                {
                    "sources": [
                        {
                            "source_slot_id": s["id"],
                            "expected_source_version": s["version"],
                            "generation_request_id": s["generation_request_id"],
                        }
                    ]
                },
            )
            assert r["command"]["state"] == "completed"
            assert h.w["sources"][0]["state"] == "cancelled"
            h.extractor.release.set()
            await task
            assert h.w["sources"][0]["state"] == "obsolete"
            assert h.w["units"] == []
            assert await h.db[CLEANUP].count_documents({}) == 1
            job = await h.db.ai_draft_jobs.find_one({})
            assert job["status"] == "workflow_obsolete"
            assert (
                h.extractor.calls == 1 and await h.db.inventory.count_documents({}) == 0
            )
            usage = await h.db.ai_usage_daily.find_one({})
            assert usage["draft_jobs_created"] == 1

    asyncio.run(run())


def test_unknown_generation_replay_and_other_actor_private_denial():
    async def run():
        async with Harness() as h:
            await h.create()
            h.extractor.unknown = True
            s = deepcopy(h.w["sources"][0])
            body = {
                "source_slot_id": s["id"],
                "expected_source_version": s["version"],
                "source_text": "Synthetic source list",
            }
            r = await h.cmd("generate", body, "unknown_generate_1")
            assert r["command"]["state"] == "outcome_unknown"
            assert not h.w["sources"][0]["capabilities"]["can_generate"]
            assert (await h.cmd("generate", body, "unknown_generate_1"))["command"][
                "state"
            ] == "outcome_unknown"
            assert h.extractor.calls == 1
            await h.db.users.insert_one(
                {"id": "other", "barn_id": "barn-a", "role": "barn_manager"}
            )
            h.actor["id"] = "other"
            assert (
                await h.http.get("/api/ai/workflows/" + h.w["id"])
            ).status_code == 404
            h.actor = h.user
            await h.db.users.update_one(
                {"id": "author"}, {"$set": {"status": "suspended"}}
            )
            assert (
                await h.http.get("/api/ai/workflows/" + h.w["id"])
            ).status_code == 403

    asyncio.run(run())


def test_cancel_before_unit_commit_and_committed_receipt_preserved(monkeypatch):
    async def run():
        async with Harness() as h:
            await h.create()
            await h.generate()
            await h.review()
            original_apply = Coordinator.apply_plan

            async def pause(*args):
                return None

            monkeypatch.setattr(Coordinator, "apply_plan", pause)
            body = h.selection(h.w["units"][:2])
            old_unit = deepcopy(h.w["units"][0])
            await h.cmd("confirm", body, "cancel_plan_1")
            u = h.w["units"][0]
            await h.cmd(
                "cancel",
                {
                    "units": [
                        {"unit_id": u["id"], "expected_unit_version": u["version"]}
                    ]
                },
            )
            c = await h.db[COMMANDS].find_one({"request_id": "cancel_plan_1"})
            await original_apply(Coordinator(h.db), h.w["id"], c, h.user)
            assert await h.db.inventory.count_documents({}) == 0
            await h.refresh()
            second = h.w["units"][1]
            monkeypatch.setattr(Coordinator, "apply_plan", original_apply)
            prior = deepcopy(second)
            await h.cmd("confirm", h.selection([second]), "committed_plan_1")
            saved = deepcopy(h.w["units"][1]["receipt"])
            r = await h.cmd(
                "cancel",
                {
                    "units": [
                        {
                            "unit_id": prior["id"],
                            "expected_unit_version": prior["version"],
                        }
                    ]
                },
            )
            assert r["command"]["state"] == "completed"
            assert h.w["units"][1]["receipt"] == saved
            assert await h.db.inventory.count_documents({}) == 1

    asyncio.run(run())


def test_multisource_preserves_two_results_upload_failure_cancel_and_reopen():
    async def run():
        async with Harness() as h:
            await h.create(3)
            h.extractor.count = 1
            await h.generate(0)
            await h.generate(1)
            await h.review()
            # Distinct names produce two independent official receipts.
            u = deepcopy(h.w["units"][1])
            u["fields"]["name"] = "Second source item"
            await h.review([u])
            await h.cmd("confirm", h.selection(), "two_source_confirm")
            assert await h.db.inventory.count_documents({}) == 2
            s = h.w["sources"][2]
            await h.cmd(
                "source_failed",
                {
                    "source_slot_id": s["id"],
                    "expected_source_version": s["version"],
                    "reason": "upload_failed",
                },
            )
            s = h.w["sources"][2]
            await h.cmd(
                "cancel",
                {
                    "sources": [
                        {
                            "source_slot_id": s["id"],
                            "expected_source_version": s["version"],
                        }
                    ]
                },
            )
            fresh = await Coordinator(h.db).response(h.w["id"], h.user)
            assert len([u for u in fresh["workflow"]["units"] if u["receipt"]]) == 2
            assert (
                fresh["workflow"]["sources"][2]["capabilities"]["can_generate"] is True
            )
            assert h.extractor.calls == 2

    asyncio.run(run())


def test_cleanup_consumer_known_file_restart_limits_and_in_use_hold():
    async def run():
        async with Harness() as h:
            await h.create()
            await h.generate()
            s = h.w["sources"][0]
            await h.cmd(
                "cancel",
                {
                    "sources": [
                        {
                            "source_slot_id": s["id"],
                            "expected_source_version": s["version"],
                            "generation_request_id": s["generation_request_id"],
                        }
                    ]
                },
            )
            job = await h.db.ai_draft_jobs.find_one({})
            await h.db.ai_draft_jobs.update_one(
                {"id": job["id"]},
                {
                    "$set": {
                        "provider_file_cleanup": {
                            "status": "cleanup_pending",
                            "file_id": "file-SyntheticOnly",
                            "attempts": [],
                        }
                    }
                },
            )

            class Delete:
                calls = 0

                def configured(self):
                    return True

                async def delete_remote_file(self, file_id):
                    assert file_id == "file-SyntheticOnly"
                    self.calls += 1
                    return (
                        "transport_outcome_unknown"
                        if self.calls == 1
                        else "provider_confirmed_deleted"
                    )

            delete = Delete()
            first = await run_pass(h.db, delete)
            assert first["attempted"] == 1
            assert (await h.db[CLEANUP].find_one({}))["state"] == "scheduled"
            second = await run_pass(h.db, delete)
            assert second["attempted"] == 1
            assert (await h.db[CLEANUP].find_one({}))["state"] == "confirmed_deleted"
            assert (await run_pass(h.db, delete))["attempted"] == 0
            assert delete.calls == 2
            data = await h.refresh()
            assert "file-SyntheticOnly" not in str(data)

    asyncio.run(run())


def test_duplicate_skip_and_concurrent_distinct_confirmations():
    async def run():
        async with Harness() as h:
            await h.create()
            await h.generate()
            await h.review()
            payload = h.selection(h.w["units"][:1])
            wid = h.w["id"]

            async def submit(key):
                return await h.http.post(
                    "/api/ai/workflows/" + wid + "/commands",
                    json={"request_id": key, "action": "confirm", "payload": payload},
                )

            results = await asyncio.gather(
                submit("parallel_confirm_a"), submit("parallel_confirm_b")
            )
            assert all(r.status_code == 200 for r in results)
            assert sorted(r.json()["command"]["state"] for r in results) == [
                "completed",
                "rejected",
            ]
            assert await h.db.inventory.count_documents({}) == 1
            await h.refresh()
            second = deepcopy(h.w["units"][1])
            second["fields"]["name"] = h.w["units"][0]["fields"]["name"]
            await h.review([second])
            r = await h.cmd("confirm", h.selection([h.w["units"][1]]))
            assert r["command"]["outcomes"][0]["state"] == "duplicate_skipped"
            assert (
                r["command"]["outcomes"][0]["receipt"]["official_records_written"]
                is False
            )
            assert await h.db.inventory.count_documents({}) == 1

    asyncio.run(run())


def test_unit_transaction_rollback_and_lost_commit_replay(monkeypatch):
    async def run():
        async with Harness() as h:
            await h.create()
            await h.generate()
            await h.review()
            original = Coordinator.write_unit

            async def after_insert_failure(self, *args):
                await original(self, *args)
                raise RuntimeError("Simulated DB reply loss inside transaction")

            monkeypatch.setattr(Coordinator, "write_unit", after_insert_failure)
            body = h.selection(h.w["units"][:1])
            r = await h.cmd("confirm", body, "rollback_confirm_1")
            assert r["command"]["state"] == "running"
            assert await h.db.inventory.count_documents({}) == 0
            assert await h.db.ai_draft_reviews.count_documents({}) == 0
            monkeypatch.setattr(Coordinator, "write_unit", original)
            assert (await h.cmd("confirm", body, "rollback_confirm_1"))["command"][
                "state"
            ] == "running"
            assert await h.db.inventory.count_documents({}) == 0
            # Exact cancellation durably fences this uncommitted unit.
            u = h.w["units"][0]
            await h.cmd(
                "cancel",
                {
                    "units": [
                        {"unit_id": u["id"], "expected_unit_version": u["version"]}
                    ]
                },
            )
            # A different reviewed unit commits, but aggregate HTTP reply is lost
            # at the caller boundary; same request recovers its unchanged receipt.
            body = h.selection([h.w["units"][1]])
            r = await h.cmd("confirm", body, "lost_reply_confirm_1")
            receipt = deepcopy(r["command"])
            assert (await h.cmd("confirm", body, "lost_reply_confirm_1"))[
                "command"
            ] == receipt
            assert await h.db.inventory.count_documents({}) == 1

    asyncio.run(run())


def test_generation_completion_publication_unknown_preserves_running_claim(monkeypatch):
    async def run():
        async with Harness() as h:
            await h.create()
            original = Coordinator.finish_job

            async def publication_lost(*args):
                raise RuntimeError("Synthetic commit outcome unknown")

            monkeypatch.setattr(Coordinator, "finish_job", publication_lost)
            r = await h.generate(key="publication_unknown_1")
            assert r["command"]["state"] == "running"
            assert h.w["sources"][0]["state"] == "running"
            assert (await h.db.ai_draft_jobs.find_one({}))["status"] == "running"
            assert not h.w["sources"][0]["capabilities"]["can_generate"]
            assert h.extractor.calls == 1
            monkeypatch.setattr(Coordinator, "finish_job", original)
            await h.refresh()
            assert h.extractor.calls == 1

    asyncio.run(run())


def test_legacy_job_save_is_guarded_and_current_lane_authority_denied():
    async def run():
        async with Harness() as h:
            await h.create()
            await h.generate()
            job = h.w["sources"][0]["job"]
            r = await h.http.post(
                "/api/ai/draft-jobs/" + job["id"] + "/official-save",
                json={
                    "expected_output_version": job["output_version"],
                    "idempotency_key": "legacy_attempt_1",
                    "lane": "inventory_supply",
                    "items": [{"name": "No bypass", "review_status": "reviewed"}],
                },
            )
            assert (
                r.status_code == 409
                and r.json()["detail"]["code"] == "workflow_review_required"
            )
            await h.db.users.update_one(
                {"id": "author"}, {"$set": {"role": "horse_owner"}}
            )
            h.actor["role"] = "horse_owner"
            r = await h.review()
            assert r["command"]["state"] == "rejected"
            assert await h.db.inventory.count_documents({}) == 0

    asyncio.run(run())


def test_cancel_and_unit_transaction_actual_interleaving_preserves_winner(monkeypatch):
    async def run():
        async with Harness() as h:
            await h.create()
            await h.generate()
            await h.review()
            entered, release = asyncio.Event(), asyncio.Event()
            original = Coordinator.write_unit
            first = True

            async def paused_write(self, *args):
                nonlocal first
                if first:
                    first = False
                    entered.set()
                    await release.wait()
                return await original(self, *args)

            monkeypatch.setattr(Coordinator, "write_unit", paused_write)
            wid = h.w["id"]
            u = deepcopy(h.w["units"][0])
            body = h.selection([u])
            pending = asyncio.create_task(
                h.http.post(
                    "/api/ai/workflows/" + wid + "/commands",
                    json={
                        "request_id": "racing_save_1",
                        "action": "confirm",
                        "payload": body,
                    },
                )
            )
            await asyncio.wait_for(entered.wait(), 5)
            cancel = await h.cmd(
                "cancel",
                {
                    "units": [
                        {"unit_id": u["id"], "expected_unit_version": u["version"]}
                    ]
                },
                "racing_cancel_1",
            )
            assert cancel["command"]["state"] == "completed"
            release.set()
            result = await pending
            assert result.status_code == 200
            assert await h.db.inventory.count_documents({}) == 0
            assert result.json()["workflow"]["units"][0]["state"] == "cancelled"

    asyncio.run(run())


@pytest.mark.parametrize(
    "kind", ["in_use", "unknown_id", "unknown_operation", "limit", "revoked"]
)
def test_cleanup_holds_unsafe_and_exhausted_journals(kind):
    async def run():
        async with Harness() as h:
            await h.create()
            await h.generate()
            s = h.w["sources"][0]
            await h.cmd(
                "cancel",
                {
                    "sources": [
                        {
                            "source_slot_id": s["id"],
                            "expected_source_version": s["version"],
                            "generation_request_id": s["generation_request_id"],
                        }
                    ]
                },
            )
            job = await h.db.ai_draft_jobs.find_one({})
            state = {
                "status": "cleanup_pending",
                "file_id": "file-SyntheticOnly",
                "attempts": [],
            }
            update = {}
            if kind == "in_use":
                state["status"] = "in_use"
            if kind == "unknown_id":
                state = {"status": "upload_outcome_unknown", "attempts": []}
            if kind == "unknown_operation":
                update["status"] = "extraction_outcome_unknown"
            if kind == "limit":
                state["attempts"] = [
                    {"request_id": f"prior_{i}", "outcome": "transport_outcome_unknown"}
                    for i in range(3)
                ]
            if kind == "revoked":
                await h.db.users.update_one(
                    {"id": "author"}, {"$set": {"disabled": True}}
                )
            await h.db.ai_draft_jobs.update_one(
                {"id": job["id"]}, {"$set": {"provider_file_cleanup": state, **update}}
            )

            class NoDelete:
                def configured(self):
                    return True

                async def delete_remote_file(self, _):
                    raise AssertionError("No provider call is allowed")

            assert (await run_pass(h.db, NoDelete()))["attempted"] == 0
            assert (await h.db[CLEANUP].find_one({}))["state"] == "held"
            assert (await h.db.ai_draft_jobs.find_one({}))[
                "provider_file_cleanup"
            ] == state

    asyncio.run(run())


def test_recovery_shape_parallel_attempts_and_fixed_workflow_binding():
    from core.input_recovery import validate_payload, authorize
    from core.recovery_ai_workflow import SCHEMA

    async def run():
        async with Harness() as h:
            await h.create()
            s = h.w["sources"][0]
            gen = {
                "request_id": "recovered_generation",
                "action": "generate",
                "payload": {
                    "source_slot_id": s["id"],
                    "expected_source_version": s["version"],
                    "source_text": "Synthetic note",
                },
            }
            cancel = {
                "request_id": "recovered_cancel",
                "action": "cancel",
                "payload": {
                    "sources": [
                        {
                            "source_slot_id": s["id"],
                            "expected_source_version": s["version"],
                        }
                    ]
                },
            }
            payload = {
                "workflowId": h.w["id"],
                "sources": [],
                "edits": {},
                "selectedUnitIds": [],
                "attempts": {
                    "source": {
                        "request_id": gen["request_id"],
                        "action": "generate",
                        "body": gen,
                    },
                    "cancel": {
                        "request_id": cancel["request_id"],
                        "action": "cancel",
                        "body": cancel,
                    },
                },
            }
            validate_payload("ai_workflow", payload)
            context = {
                "adapter": "ai_workflow",
                "record_id": h.w["id"],
                "source_version": SCHEMA,
            }
            await authorize(h.db, h.user, context)
            await h.db[WORKFLOWS].update_one(
                {"id": h.w["id"]}, {"$inc": {"revision": 7}}
            )
            await authorize(h.db, h.user, context)
            invalid = deepcopy(payload)
            invalid["sources"] = [{"attachment": {"upload_url": "https://invalid"}}]
            with pytest.raises(HTTPException):
                validate_payload("ai_workflow", invalid)
            other = {**h.user, "id": "other"}
            await h.db.users.insert_one(dict(other))
            with pytest.raises(HTTPException):
                await authorize(h.db, other, context)

    asyncio.run(run())


def test_encrypted_recovery_reopens_parallel_identities_and_refuses_discard(
    monkeypatch,
):
    from core import input_recovery as recovery
    from core.recovery_ai_workflow import SCHEMA
    from test_input_recovery import encrypted
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    import json

    monkeypatch.setenv("INPUT_RECOVERY_ENABLED", "true")
    monkeypatch.setenv("INPUT_RECOVERY_ACTIVE_KEY_ID", "a4-test")
    monkeypatch.setenv(
        "INPUT_RECOVERY_KEYRING_JSON",
        json.dumps({"a4-test": recovery.b64(bytes(range(32)))}),
    )
    monkeypatch.setenv(
        "INPUT_RECOVERY_RETENTION_POLICY_ID", "test-only-not-production-authority"
    )

    async def run():
        async with Harness() as h:
            await h.create()
            s = h.w["sources"][0]
            store = recovery.RecoveryStore(h.db)
            context = {
                "adapter": "ai_workflow",
                "record_id": h.w["id"],
                "source_version": SCHEMA,
            }
            opened = await store.open(h.user, context)
            body = {
                "request_id": "encrypted_generate_1",
                "action": "generate",
                "payload": {
                    "source_slot_id": s["id"],
                    "expected_source_version": s["version"],
                    "source_text": "Private interrupted A4 source",
                },
            }
            payload = {
                "workflowId": h.w["id"],
                "attempts": {
                    "source": {
                        "request_id": body["request_id"],
                        "action": "generate",
                        "body": body,
                    }
                },
            }
            envelope = encrypted(opened, payload)
            await store.save(opened["draft_id"], h.user, envelope)
            await h.db[WORKFLOWS].update_one(
                {"id": h.w["id"]}, {"$inc": {"revision": 5}}
            )
            restored = await recovery.RecoveryStore(h.db).open(h.user, context)
            snap = restored["snapshot"]
            plain = AESGCM(recovery.unb64(restored["key_b64"])).decrypt(
                recovery.unb64(snap["nonce_b64"]),
                recovery.unb64(snap["ciphertext_b64"]),
                recovery.canonical({**restored["binding"], "revision": 1}),
            )
            assert json.loads(plain) == payload
            row = await h.db.private_input_recovery.find_one(
                {"draft_id": opened["draft_id"]}
            )
            assert "Private interrupted A4 source" not in str(row)
            with pytest.raises(HTTPException) as held:
                await store.discard(opened["draft_id"], h.user, 1)
            assert held.value.status_code == 409
            assert (
                h.extractor.calls == 0 and await h.db.inventory.count_documents({}) == 0
            )

    asyncio.run(run())


def test_invalid_later_cancel_target_commits_no_cleanup_task():
    async def run():
        async with Harness() as h:
            await h.create(2)
            targets = [
                {"source_slot_id": s["id"], "expected_source_version": s["version"]}
                for s in h.w["sources"]
            ]
            targets[1]["unsupported"] = True
            r = await h.cmd("cancel", {"sources": targets})
            assert r["command"]["state"] == "rejected"
            assert all(s["state"] == "empty" for s in h.w["sources"])
            assert await h.db[CLEANUP].count_documents({}) == 0

    asyncio.run(run())


def test_current_membership_and_session_revocation_rechecked():
    async def run():
        async with Harness() as h:
            await h.create()
            await h.db.users.update_one(
                {"id": "author"}, {"$set": {"session_version": 1}}
            )
            assert (
                await h.http.get("/api/ai/workflows/" + h.w["id"])
            ).status_code == 401
            h.actor["session_version"] = 1
            assert (
                await h.http.get("/api/ai/workflows/" + h.w["id"])
            ).status_code == 200
            await h.db.users.update_one(
                {"id": "author"}, {"$set": {"barn_id": "barn-b"}}
            )
            assert (
                await h.http.get("/api/ai/workflows/" + h.w["id"])
            ).status_code == 403

    asyncio.run(run())


def test_whole_output_conflict_and_explicit_reviewed_b_retry(monkeypatch):
    async def run():
        async with Harness() as h:
            await h.create()
            await h.generate()
            await h.review()
            original = Coordinator.write_unit
            body = h.selection(h.w["units"][:2])
            first = True

            async def conflict_later(self, w, u, *args):
                nonlocal first
                receipt = await original(self, w, u, *args)
                if first:
                    first = False
                    w["units"][1]["version"] = "b" * 64
                return receipt

            monkeypatch.setattr(Coordinator, "write_unit", conflict_later)
            partial = await h.cmd("confirm", body, "explicit_b_plan_1")
            assert partial["command"]["state"] == "partial"
            a_receipt = deepcopy(h.w["units"][0]["receipt"])
            monkeypatch.setattr(Coordinator, "write_unit", original)
            await h.review([h.w["units"][1]])
            await h.cmd("confirm", h.selection([h.w["units"][1]]), "explicit_b_plan_2")
            assert await h.db.inventory.count_documents({}) == 2
            assert h.w["units"][0]["receipt"] == a_receipt
            remaining = h.selection([h.w["units"][2]])
            job = await h.db.ai_draft_jobs.find_one({})
            result = deepcopy(job["draft_result"])
            result["new_private_note"] = "Output changed"
            await h.db.ai_draft_jobs.update_one(
                {"id": job["id"]}, {"$set": {"draft_result": result}}
            )
            refused = await h.cmd("confirm", remaining, "whole_output_stale")
            assert refused["command"]["state"] == "rejected"
            assert await h.db.inventory.count_documents({}) == 2

    asyncio.run(run())


def test_queued_cleanup_survives_new_source_attempt_and_has_finite_ceiling():
    async def run():
        async with Harness() as h:
            await h.create()
            await h.generate()
            s = deepcopy(h.w["sources"][0])
            await h.cmd(
                "cancel",
                {
                    "sources": [
                        {
                            "source_slot_id": s["id"],
                            "expected_source_version": s["version"],
                            "generation_request_id": s["generation_request_id"],
                        }
                    ]
                },
            )
            old_job = await h.db.ai_draft_jobs.find_one({})
            await h.db.ai_draft_jobs.update_one(
                {"id": old_job["id"]},
                {
                    "$set": {
                        "provider_file_cleanup": {
                            "status": "cleanup_pending",
                            "file_id": "file-old-cancelled-source",
                            "attempts": [],
                        }
                    }
                },
            )
            await h.generate(key="explicit_later_generation")

            class Delete:
                calls = []

                def configured(self):
                    return True

                async def delete_remote_file(self, value):
                    self.calls.append(value)
                    return "provider_response_unconfirmed"

            delete = Delete()
            for _ in range(5):
                await run_pass(h.db, delete)
            assert delete.calls == ["file-old-cancelled-source"] * 3
            assert (await h.db[CLEANUP].find_one({}))["state"] == "held"
            new_job = await h.db.ai_draft_jobs.find_one(
                {"id": h.w["sources"][0]["job_id"]}
            )
            assert new_job["id"] != old_job["id"] and new_job["status"] == "draft_ready"
            assert h.extractor.calls == 2

    asyncio.run(run())


def test_duplicate_generation_command_receipt_and_fingerprint_conflict():
    async def run():
        async with Harness() as h:
            await h.create()
            s = deepcopy(h.w["sources"][0])
            payload = {
                "source_slot_id": s["id"],
                "expected_source_version": s["version"],
                "source_text": "Exact synthetic input",
            }
            body = {
                "request_id": "parallel_generation",
                "action": "generate",
                "payload": payload,
            }
            path = "/api/ai/workflows/" + h.w["id"] + "/commands"
            responses = await asyncio.gather(
                h.http.post(path, json=body), h.http.post(path, json=body)
            )
            assert all(r.status_code == 200 for r in responses)
            assert h.extractor.calls == 1
            assert (await h.db.ai_usage_daily.find_one({}))["draft_jobs_created"] == 1
            altered = deepcopy(body)
            altered["payload"]["source_text"] = "Different input"
            r = await h.http.post(path, json=altered)
            assert (
                r.status_code == 409
                and r.json()["detail"]["code"] == "workflow_request_conflict"
            )
            assert h.extractor.calls == 1

    asyncio.run(run())


def test_legacy_queue_fake_exists_matches_missing_and_present_fields():
    from test_ai_draft_pipeline import FakeCollection

    async def run():
        c = FakeCollection()
        await c.insert_one({"id": "legacy"})
        await c.insert_one({"id": "owned", "workflow_id": "workflow"})
        assert [
            r["id"]
            for r in await c.find({"workflow_id": {"$exists": False}}).to_list(10)
        ] == ["legacy"]
        assert [
            r["id"]
            for r in await c.find({"workflow_id": {"$exists": True}}).to_list(10)
        ] == ["owned"]

    asyncio.run(run())


def test_cancel_reconciles_interrupted_confirmation_receipt_without_resuming(
    monkeypatch,
):
    async def run():
        async with Harness() as h:
            await h.create()
            await h.generate()
            await h.review()

            async def stopped(*args):
                return None

            monkeypatch.setattr(Coordinator, "apply_plan", stopped)
            body = h.selection()
            await h.cmd("confirm", body, "interrupted_cancelled_plan")
            u = h.w["units"][0]
            await h.cmd(
                "cancel",
                {
                    "units": [
                        {"unit_id": u["id"], "expected_unit_version": u["version"]}
                    ]
                },
            )
            r = await h.http.get(
                "/api/ai/workflows/"
                + h.w["id"]
                + "/commands/interrupted_cancelled_plan"
            )
            assert r.status_code == 200
            assert r.json()["command"]["state"] == "cancelled"
            assert [o["state"] for o in r.json()["command"]["outcomes"]] == [
                "cancelled",
                "not_started",
                "not_started",
            ]
            assert await h.db.inventory.count_documents({}) == 0
            assert await h.db.ai_usage_daily.count_documents({}) == 1

    asyncio.run(run())


def test_owned_job_readback_does_not_invent_legacy_partial_hold_or_allow_cleanup_bypass():
    async def run():
        async with Harness() as h:
            await h.create()
            await h.generate()
            await h.review()
            await h.cmd("confirm", h.selection(h.w["units"][:1]))
            job = h.w["sources"][0]["job"]
            r = await h.http.get("/api/ai/draft-jobs/" + job["id"])
            assert (
                r.status_code == 200
                and r.json()["job"]["official_records_written"] is True
            )
            assert "save_reconciliation" not in r.json()["job"]
            assert r.json()["job"]["workflow_id"] == h.w["id"]
            cleanup = await h.http.post(
                "/api/ai/draft-jobs/" + job["id"] + "/provider-file-cleanup",
                json={"request_id": "manual_bypass_cleanup"},
            )
            assert (
                cleanup.status_code == 409
                and cleanup.json()["detail"]["code"] == "workflow_cleanup_required"
            )

    asyncio.run(run())


async def work_assignment_fixture(h, *, actor_role="barn_manager", count=1):
    await h.db.users.update_one({"id": h.user["id"]}, {"$set": {"role": actor_role}})
    h.actor["role"] = actor_role
    await h.db.users.insert_one(
        {
            "id": "staff-a",
            "barn_id": "barn-a",
            "role": "groom",
            "full_name": "Synthetic Staff",
            "email": "private@example.invalid",
            "account_status": "active",
        }
    )

    async def extract(**kwargs):
        h.extractor.calls += 1
        return {
            "draft_work_ticket_candidates": [
                {
                    "name": "Repair " + str(i),
                    "title": "Repair " + str(i),
                    "details": "Synthetic repair",
                    "assigned_user_id": "staff-a",
                    "assigned_role": "groom",
                    "confidence": 0.9,
                }
                for i in range(count)
            ]
        }

    h.extractor.extract = extract
    await h.create(source_type="voice_transcript")
    await h.generate()


@pytest.mark.parametrize("actor_role", ["trainer", "groom"])
def test_workflow_nonmanager_suggestion_requires_explicit_unassigned(actor_role):
    async def run():
        async with Harness() as h:
            await work_assignment_fixture(h, actor_role=actor_role)
            assert h.w["capabilities"]["can_assign"] is False
            refused = await h.review()
            assert refused["command"]["state"] == "rejected"
            assert refused["command"]["error_code"] == "workflow_assignment_unavailable"
            assert await h.db.ai_work_repair_tickets.count_documents({}) == 0
            unassigned = deepcopy(h.w["units"][0])
            unassigned["fields"].update(assigned_user_id=None, assigned_role=None)
            assert (await h.review([unassigned]))["command"]["state"] == "completed"
            assert (await h.cmd("confirm", h.selection()))["command"][
                "state"
            ] == "completed"
            official = await h.db.ai_work_repair_tickets.find_one({})
            assert (
                official["assigned_user_id"] is None
                and official["assigned_role"] is None
            )
            job = await h.db.ai_draft_jobs.find_one({})
            assert (
                job["draft_result"]["draft_work_ticket_candidates"][0][
                    "assigned_user_id"
                ]
                == "staff-a"
            )

    asyncio.run(run())


def test_workflow_authorized_picker_identity_is_reviewed_and_saved():
    async def run():
        async with Harness() as h:
            await work_assignment_fixture(h)
            assert h.w["capabilities"]["can_assign"] is True
            await h.review()
            binding = h.w["units"][0]["assignment"]
            assert binding["display_name"] == "Synthetic Staff"
            assert binding["user_id"] == "staff-a" and binding["role"] == "groom"
            assert "email" not in binding and len(binding["basis_version"]) == 64
            result = await h.cmd("confirm", h.selection())
            assert result["command"]["state"] == "completed"
            official = await h.db.ai_work_repair_tickets.find_one({})
            assert (
                official["assigned_user_id"] == "staff-a"
                and official["assigned_role"] == "groom"
            )

    asyncio.run(run())


@pytest.mark.parametrize(
    "target_change",
    [
        {"barn_id": "barn-other"},
        {"account_status": "suspended"},
        {"disabled": True},
        {"is_active": False},
        {"deleted_at": "2026-10-17"},
        {"role": "horse_owner"},
        {"role": "trainer"},
    ],
)
def test_workflow_unavailable_or_wrong_role_assignee_zero_effects(target_change):
    async def run():
        async with Harness() as h:
            await work_assignment_fixture(h)
            await h.db.users.update_one({"id": "staff-a"}, {"$set": target_change})
            response = await h.review()
            assert response["command"]["state"] == "rejected"
            assert response["command"]["error_code"] == "workflow_assignee_changed"
            assert h.w["units"][0]["state"] == "needs_review"
            assert await h.db.ai_work_repair_tickets.count_documents({}) == 0
            assert await h.db.ai_draft_reviews.count_documents({}) == 0

    asyncio.run(run())


@pytest.mark.parametrize(
    "target_change",
    [
        {"barn_id": "barn-other"},
        {"account_status": "suspended"},
        {"role": "trainer"},
        {"full_name": "Changed staff identity"},
    ],
)
def test_workflow_assignee_change_after_review_refuses_confirmation(target_change):
    async def run():
        async with Harness() as h:
            await work_assignment_fixture(h)
            await h.review()
            body = h.selection()
            await h.db.users.update_one({"id": "staff-a"}, {"$set": target_change})
            response = await h.cmd("confirm", body, "changed_assignment_1")
            assert response["command"]["state"] == "rejected"
            assert response["command"]["error_code"] == "workflow_assignee_changed"
            assert await h.db.ai_work_repair_tickets.count_documents({}) == 0
            assert (await h.cmd("confirm", body, "changed_assignment_1"))[
                "command"
            ] == response["command"]

    asyncio.run(run())


def test_workflow_assignment_revalidated_after_plan_claim(monkeypatch):
    async def run():
        async with Harness() as h:
            await work_assignment_fixture(h)
            await h.review()
            original = Coordinator.apply_plan

            async def deactivate(self, wid, command, user):
                await self.db.users.update_one(
                    {"id": "staff-a"}, {"$set": {"disabled": True}}
                )
                return await original(self, wid, command, user)

            monkeypatch.setattr(Coordinator, "apply_plan", deactivate)
            result = await h.cmd("confirm", h.selection())
            assert result["command"]["state"] == "rejected"
            assert result["command"]["error_code"] == "workflow_assignee_changed"
            assert result["command"]["outcomes"][0]["official_records_written"] is False
            assert await h.db.ai_work_repair_tickets.count_documents({}) == 0

    asyncio.run(run())


def test_workflow_assignment_permission_is_current_at_confirmation():
    async def run():
        async with Harness() as h:
            await work_assignment_fixture(h)
            await h.review()
            await h.db.users.update_one(
                {"id": h.user["id"]}, {"$set": {"role": "trainer"}}
            )
            response = await h.cmd("confirm", h.selection())
            assert response["command"]["state"] == "rejected"
            assert (
                response["command"]["error_code"] == "workflow_assignment_unavailable"
            )
            assert response["workflow"]["capabilities"]["can_assign"] is False
            assert await h.db.ai_work_repair_tickets.count_documents({}) == 0

    asyncio.run(run())


def test_workflow_role_only_assignment_uses_existing_allowed_roles():
    async def run():
        async with Harness() as h:
            await work_assignment_fixture(h)
            u = deepcopy(h.w["units"][0])
            u["fields"].update(
                assigned_user_id=None, assigned_role="invented_staff_role"
            )
            response = await h.review([u])
            assert (
                response["command"]["error_code"] == "workflow_assignment_unavailable"
            )
            assert await h.db.ai_work_repair_tickets.count_documents({}) == 0
            u["fields"]["assigned_role"] = "groom"
            await h.review([u])
            assert h.w["units"][0]["assignment"] == {"kind": "role", "role": "groom"}
            assert (await h.cmd("confirm", h.selection()))["command"][
                "state"
            ] == "completed"
            record = await h.db.ai_work_repair_tickets.find_one({})
            assert (
                record["assigned_user_id"] is None
                and record["assigned_role"] == "groom"
            )

    asyncio.run(run())


@pytest.mark.parametrize(
    "source_type,extraction,collection",
    [
        ("photo_inventory", None, "inventory"),
        ("training_note", {"draft_work_ticket_candidates": [{"title": "Fix stall 4 latch", "details": "Sticks when wet"}]},
         "ai_work_repair_tickets"),
    ],
    ids=["inventory", "work_ticket"],
)
def test_the_workflow_view_previews_exactly_what_confirm_writes(source_type, extraction, collection):
    # FF-05-R008: the confirmation shows the server's own values, so it can't drift from the save.
    async def run():
        async with Harness() as h:
            if extraction is not None:
                async def extract(**kwargs):
                    return deepcopy(extraction)
                h.extractor.extract = extract
            await h.create(source_type=source_type)
            await h.generate()
            assert "official_preview" not in h.w["units"][0]  # not reviewed yet, so not confirmable
            await h.review()
            unit = h.w["units"][0]
            preview = unit["official_preview"]
            assert unit["lane"] == ("inventory_supply" if collection == "inventory" else "work_task_repair")
            await h.cmd("confirm", h.selection([unit]), "preview_confirm_1")
            saved = await h.db[collection].find_one(
                {"source_workflow_unit_id": unit["id"]}, {"_id": 0}
            )
            assert saved and {key: saved[key] for key in preview} == preview
            done = (await h.refresh())["units"][0]
            assert done["state"] == "completed" and "official_preview" not in done

    asyncio.run(run())


def test_official_values_apply_the_ticket_defaults_and_list_notes():
    from core.ai_workflows import official_values

    assert official_values(
        "work_task_repair", {"name": "Latch", "notes": "Stall 4", "due_date": "2026-11-05"}
    ) == {
        "name": "Latch", "notes": ["Stall 4"], "title": "Latch", "type": "repair",
        "details": "Latch", "priority": "standard", "due_date": "2026-11-05",
        "assigned_user_id": None, "assigned_role": None, "status": "open",
    }
    inventory = official_values("inventory_supply", {"name": "Hay", "category": "", "storage_location": "Loft"})
    assert inventory["category"] == "uncategorized" and inventory["location"] == inventory["storage_location"] == "Loft"
    assert inventory["notes"] == [] and inventory["quantity"] is None
