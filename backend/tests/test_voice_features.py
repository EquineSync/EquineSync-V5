"""Siri voice actions, phase 1: switch, origin, feed review, read-back routes.

Real local Mongo (INPUT_RECOVERY_TEST_MONGO_URL). Synthetic barn only.
"""
import asyncio
import os
import uuid
from types import SimpleNamespace
from unittest.mock import patch

import httpx
import pytest
from fastapi import FastAPI
from motor.motor_asyncio import AsyncIOMotorClient

from core import voice_features as vf

pytestmark = pytest.mark.skipif(not os.environ.get("INPUT_RECOVERY_TEST_MONGO_URL"),
                                reason="Set INPUT_RECOVERY_TEST_MONGO_URL to an isolated local Mongo instance")
ON = {"VOICE_FEATURES": "siri"}
SIRI = {"X-Client-Origin": "siri"}
GROOM = {"id": "groom-v", "role": "groom", "barn_id": "barn-v", "email": "groom-v@example.com"}


class Harness:
    async def __aenter__(self):
        self.client = AsyncIOMotorClient(os.environ["INPUT_RECOVERY_TEST_MONGO_URL"], serverSelectionTimeoutMS=3000)
        self.db = self.client["es_voice_test_" + uuid.uuid4().hex]
        self.actor = dict(GROOM)
        await self.db.users.insert_one(dict(GROOM))
        await self.db.horses.insert_many([
            {"id": "horse-j", "barn_id": "barn-v", "name": "Juniper", "barn_name": "June"},
            {"id": "horse-k", "barn_id": "barn-v", "name": "Kestrel"}])
        await self.db.tasks.insert_many([self.task("task-feed", "feed"), self.task("task-stall", "stall_clean")])
        import task_engine
        from routes.voice import build_router as voice_router

        async def current():
            return dict(self.actor)
        app = FastAPI()
        app.include_router(task_engine.build_router(self.db, current), prefix="/api")
        app.include_router(voice_router(db=self.db, get_current_user=current), prefix="/api")
        app.add_middleware(vf.VoiceOriginGate)
        self.http = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://local")
        return self

    @staticmethod
    def task(task_id, category):
        return {"id": task_id, "tenant_id": "default", "barn_id": "barn-v", "category": category,
                "title": f"Synthetic {category}", "status": "pending", "linked_horse_ids": ["horse-j"],
                "template_id": "tpl-" + category, "scheduled_at": "2026-10-27T12:00:00+00:00",
                "payload": {"hay": "2 flakes", "grain": "1 scoop"} if category == "feed" else {},
                "created_at": "2026-10-27T00:00:00+00:00", "updated_at": "2026-10-27T00:00:00+00:00"}

    async def __aexit__(self, *args):
        await self.http.aclose()
        await self.client.drop_database(self.db.name)
        self.client.close()

    async def complete(self, task_id, ccid, binding=None, headers=SIRI):
        body = {"client_completion_id": ccid, "outcome": "done"}
        if binding is not None:
            body["voice_review_binding"] = binding
        return await self.http.post(f"/api/tasks/{task_id}/complete", json=body, headers=headers)


def run(coro):
    asyncio.run(coro)


def test_siri_origin_is_refused_everywhere_while_the_switch_is_off():
    async def go():
        with patch.dict("os.environ", {"VOICE_FEATURES": ""}):
            async with Harness() as h:
                for method, path in (("GET", "/api/tasks/today"), ("POST", "/api/tasks/task-stall/complete")):
                    r = await h.http.request(method, path, json={"client_completion_id": "ccid_000001"}, headers=SIRI)
                    assert r.status_code == 403 and r.json()["detail"]["code"] == "voice_actions_unavailable"
                assert (await h.http.get("/api/voice/tasks/task-feed/review")).status_code == 404
                # Without the origin header nothing changes.
                plain = await h.complete("task-stall", "ccid_plain_1", headers={})
                assert plain.status_code == 200
    run(go())


def test_voice_feed_completion_needs_the_current_instruction_binding():
    async def go():
        with patch.dict("os.environ", ON):
            async with Harness() as h:
                missing = await h.complete("task-feed", "ccid_feed_01")
                assert missing.status_code == 409 and missing.json()["detail"]["code"] == "feed_instructions_review_required"
                review = (await h.http.get("/api/voice/tasks/task-feed/review", headers=SIRI)).json()
                assert review["review_required"] is True and review["instructions"] == {"hay": "2 flakes", "grain": "1 scoop"}
                assert review["horses"] == [{"id": "horse-j", "name": "June"}]
                # The plan changes after Siri read it back.
                await h.db.tasks.update_one({"id": "task-feed"}, {"$set": {"payload": {"hay": "3 flakes"},
                                                                         "updated_at": "2026-10-27T09:00:00+00:00"}})
                stale = await h.complete("task-feed", "ccid_feed_02", review["binding"])
                assert stale.status_code == 409
                fresh = (await h.http.get("/api/voice/tasks/task-feed/review", headers=SIRI)).json()
                done = await h.complete("task-feed", "ccid_feed_03", fresh["binding"])
                assert done.status_code == 200
                # The exact retry passes even though completing changed the task.
                again = await h.complete("task-feed", "ccid_feed_03", fresh["binding"])
                assert again.status_code == 200
                # Other categories and app-origin completions have no voice rule.
                assert (await h.complete("task-stall", "ccid_stall_1")).status_code == 200
    run(go())


def test_bulk_voice_completion_checks_each_feed_item():
    async def go():
        with patch.dict("os.environ", ON):
            async with Harness() as h:
                r = await h.http.post("/api/tasks/bulk-complete", headers=SIRI, json={"items": [
                    {"task_id": "task-feed", "client_completion_id": "ccid_bulk_01"},
                    {"task_id": "task-stall", "client_completion_id": "ccid_bulk_02"}]})
                results = {x["task_id"]: x for x in r.json()["results"]}
                assert results["task-feed"]["ok"] is False
                assert results["task-feed"]["error"]["code"] == "feed_instructions_review_required"
                assert results["task-stall"]["ok"] is True
    run(go())


def test_horse_location_by_id_and_ambiguous_names():
    async def go():
        with patch.dict("os.environ", ON):
            async with Harness() as h:
                await h.db.stall_assignments.insert_one({"id": "st1", "barn_id": "barn-v",
                    "data": {"horse_name": "June", "stall_id": "A4", "barn_area": "Main"}})
                await h.db.pasture_schedules.insert_one({"id": "p1", "barn_id": "barn-v",
                    "data": {"horse_names": "June, Kestrel", "pasture": "North", "status": "active",
                             "start_time": "08:00", "end_time": "12:00"}})
                r = (await h.http.get("/api/voice/horses/horse-j/location", headers=SIRI)).json()
                assert r["ambiguous"] is False and r["name"] == "June"
                assert [l["location_type"] for l in r["locations"]] == ["pasture"]
                assert r["locations"][0]["pasture"] == "North" and r["locations"][0]["status"] == "active"
                assert "notes" not in str(r["locations"])
                # The board matches names trimmed and case-insensitively, so must the ambiguity check.
                await h.db.horses.insert_one({"id": "horse-j2", "barn_id": "barn-v", "name": " june "})
                again = (await h.http.get("/api/voice/horses/horse-j/location", headers=SIRI)).json()
                assert again["ambiguous"] is True
                h.actor = {"id": "owner-v", "role": "horse_owner", "barn_id": "barn-v"}
                assert (await h.http.get("/api/voice/horses/horse-j/location", headers=SIRI)).status_code == 403
                assert (await h.http.get("/api/voice/horses/horse-x/location", headers=SIRI)).status_code in (403, 404)
    run(go())


def test_a_changed_meal_invalidates_an_earlier_read_back():
    async def go():
        with patch.dict("os.environ", ON):
            async with Harness() as h:
                await h.db.feed_templates.insert_one({"id": "meal-am", "barn_id": "barn-v", "meal": "morning",
                                                      "instructions": "1 scoop oats"})
                review = (await h.http.get("/api/voice/tasks/task-feed/review", headers=SIRI)).json()
                assert review["completable_by_voice"] is True
                assert review["current_feed_plans"][0]["horse_id"] == "horse-j"
                # A manager changes the meal; the task itself does not change.
                await h.db.feed_templates.update_one({"id": "meal-am"}, {"$set": {"instructions": "2 scoops oats"}})
                stale = await h.complete("task-feed", "ccid_meal_01", review["binding"])
                assert stale.status_code == 409 and stale.json()["detail"]["code"] == "feed_instructions_review_required"
                fresh = (await h.http.get("/api/voice/tasks/task-feed/review", headers=SIRI)).json()
                assert (await h.complete("task-feed", "ccid_meal_02", fresh["binding"])).status_code == 200
    run(go())


def test_feed_task_without_a_horse_cannot_be_completed_by_voice():
    async def go():
        with patch.dict("os.environ", ON):
            async with Harness() as h:
                await h.db.tasks.update_one({"id": "task-feed"}, {"$set": {"linked_horse_ids": []}})
                review = (await h.http.get("/api/voice/tasks/task-feed/review", headers=SIRI)).json()
                assert review["completable_by_voice"] is False and review["current_feed_plans"] is None
                r = await h.complete("task-feed", "ccid_nohorse", review["binding"])
                assert r.status_code == 409 and r.json()["detail"]["code"] == "feed_plan_unavailable"
    run(go())


def test_voice_skip_is_guarded_and_replays_stay_with_their_author():
    async def go():
        with patch.dict("os.environ", ON):
            async with Harness() as h:
                skip = await h.http.post("/api/tasks/task-feed/skip", headers=SIRI,
                                         json={"client_completion_id": "ccid_skip_01", "reason": "refused"})
                assert skip.status_code == 409 and skip.json()["detail"]["code"] == "feed_instructions_review_required"
                review = (await h.http.get("/api/voice/tasks/task-feed/review", headers=SIRI)).json()
                assert (await h.complete("task-feed", "ccid_auth_01", review["binding"])).status_code == 200
                h.actor = {"id": "groom-other", "role": "groom", "barn_id": "barn-v", "email": "o@example.com"}
                await h.db.users.insert_one(dict(h.actor))
                other = await h.complete("task-feed", "ccid_auth_01", review["binding"])
                assert other.status_code == 409  # the replay exemption never answers another person
    run(go())
