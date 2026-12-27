"""W1 activation path: transport, indexes and readiness, on a real replica set.

Drives POST /api/editor-commands/care_hay_assignment/assign end to end with
Identity's real A1/R1 policies and principal readiness, a real Motor
transaction, the real unique indexes and the real domain guard. Global
registries are restored after every test.
"""
from __future__ import annotations

import asyncio
import copy
import hashlib
import json
import os
import uuid
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import httpx
import pytest
from fastapi import FastAPI

from core import account_memberships as memberships
from core import care_authority_policies as policies
from core import care_editor_commands as editors
from core import care_instruction_versions as w1
from core import care_w1_activation as activation
from core import editor_commands as commands
from core import recovery_care_editors as care

BARN, HORSE, MEAL = "barn-w1", "horse-1", "meal-am"
LEAD = {"id": "lead", "role": "barn_manager", "barn_id": BARN, "home_barn_id": BARN, "home_role": "barn_manager",
        "full_name": "Lee Lead"}
GROOM = {"id": "groom", "role": "groom", "barn_id": BARN, "home_barn_id": BARN, "home_role": "groom"}
PRODUCER_INPUT = {"meal": "morning", "hay_type": "Timothy", "hay_lbs": 2.0}
ALL_PARTICIPANTS = {k: v or "test: participating" for k, v in activation.PARTICIPANT_EVIDENCE.items()}
ALL_RETIREMENT = {k: v or "test: participating" for k, v in activation.SOURCE_RETIREMENT_EVIDENCE.items()}


def _sha(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"), default=str).encode()).hexdigest()


@pytest.fixture(autouse=True)
def _restore_registries(monkeypatch):
    saved = (care._CARE_POLICIES, memberships._PRINCIPAL_BINDINGS, commands._DOMAIN_GUARD_BINDINGS, w1._W1_BINDINGS)
    monkeypatch.setattr(activation, "PARTICIPANT_EVIDENCE", dict(ALL_PARTICIPANTS))
    monkeypatch.setattr(activation, "SOURCE_RETIREMENT_EVIDENCE", dict(ALL_RETIREMENT))
    # The writer below is proved as it will run once it is open; the closed tests put the shipped value back.
    monkeypatch.setattr(activation, "CREATE_OPEN", True)

    async def no_audit(**kwargs):
        return None
    monkeypatch.setattr("core.audit.record", no_audit)
    yield
    care._CARE_POLICIES, memberships._PRINCIPAL_BINDINGS, commands._DOMAIN_GUARD_BINDINGS, w1._W1_BINDINGS = saved


async def _seed(db):
    await db.users.insert_many([{k: v for k, v in LEAD.items() if not k.startswith("home")} | {"account_status": "active"},
                                {"id": "groom", "role": "groom", "barn_id": BARN}])
    await db.horses.insert_one({"id": HORSE, "barn_id": BARN, "name": "Juniper"})
    meal = {"id": MEAL, "barn_id": BARN, **w1._ProducerMeal.model_validate(PRODUCER_INPUT).model_dump()}
    await db.feed_templates.insert_one(meal)
    scope = {"actor_id": "lead", "barn_id": BARN, "action": "feed_templates", "request_id": "save-meal-am"}
    await db.onboarding_command_receipts.insert_one({
        "_id": _sha(scope), **scope, "state": "completed", "source_version": "new",
        "fingerprint": _sha({"data": PRODUCER_INPUT, "base_version": "new"}), "result": {"id": MEAL}})


async def _activate(db, *, indexes=True):
    await memberships.ensure_principal_identity_index(db)
    assert await memberships.bind_principal_readiness(db, environ={memberships.PRINCIPAL_READINESS_ENV: "1"}) is None
    assert policies.bind_care_w1_policies({policies.ENV: "1"}) is True
    if indexes:
        assert await activation.install_indexes(db) == []
    return await activation.bind(db, {activation.ENV: "1"})


async def _body(db, request_id="assign-001", **changes):
    horse = await db.horses.find_one({"id": HORSE})
    now = datetime.now(timezone.utc)
    data = {"on": True, "horse_id": HORSE, "meal_id": MEAL,
            "horse_source_version": editors.hay_horse_source_version(horse),
            "producer": {"actor_id": "lead", "request_id": "save-meal-am", "base_version": "new"},
            "producer_input": dict(PRODUCER_INPUT),
            "effective_from": (now - timedelta(hours=1)).isoformat(),
            "effective_until": (now + timedelta(days=3)).isoformat(),
            "zone": "America/Chicago", "local_time": "07:00",
            "window_minutes_before": 0, "window_minutes_after": 30,
            "as_of": now.isoformat(), "horizon": (now + timedelta(days=3)).isoformat()}
    data.update(changes)
    return {"request_id": request_id, "base_version": "new", "original_scope": {"actor_id": "lead", "barn_id": BARN},
            "context": {"subject_id": HORSE, "record_id": MEAL, "source_version": activation.SOURCE_VERSION},
            "data": data}


def _run(scenario):
    import motor.motor_asyncio

    async def main():
        client = motor.motor_asyncio.AsyncIOMotorClient(os.environ["MONGO_URL"])
        if not (await client.admin.command("hello")).get("setName"):
            pytest.skip("W1 needs a replica set")
        db = client["es_w1_" + uuid.uuid4().hex[:12]]
        await _seed(db)

        async def call(user, method, path, **kwargs):
            async def current_user():
                return copy.deepcopy(user)
            app = FastAPI()
            app.include_router(activation.build_router(db=db, get_current_user=current_user), prefix="/api")
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as http:
                return await http.request(method, path, **kwargs)
        try:
            await scenario(db, call)
        finally:
            await client.drop_database(db.name)
            client.close()
    asyncio.run(main())


ASSIGN = "/api/editor-commands/care_hay_assignment/assign"


def test_switch_and_server_mount_are_off_by_default():
    assert activation.switch_on({}) is False and activation.switch_on({activation.ENV: "true"}) is False
    import server
    assert not any("care_hay_assignment" in getattr(r, "path", "") or "/care/w1" in getattr(r, "path", "")
                   for r in server.app.routes)


def test_end_to_end_assignment_commits_once_and_the_receipt_reads_it_back(_require_mongo):
    async def scenario(db, call):
        assert await _activate(db) is None and activation.active(db)
        first = await _body(db)
        r = await call(LEAD, "POST", ASSIGN, json=first)
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["state"] == "completed"
        result = body["result"]
        assert result["created"] >= 1
        proof = await db.care_assignment_proofs.find_one({"_id": result["proof_id"]})
        assert proof["authorization"]["action"] == "A1" and proof["result"] == result
        tasks = await db.tasks.find({w1.MARKER: result["binding_id"]}).to_list(100)
        assert len(tasks) == result["created"] and all(t["status"] == "scheduled" for t in tasks)
        assert await db.task_templates.count_documents({"_id": result["template_id"], w1.MARKER: result["binding_id"]}) == 1
        assert await db.audit_log.count_documents({"action": "care.hay_assignment.created"}) == 1
        claim = await db[commands.COLLECTION].find_one({"adapter": w1.ADAPTER})
        # Staging fenced the claim once and the receipt read that answered the
        # command fenced it again: every authorized pass bumps the revision.
        assert claim["state"] == "pending" and int(claim["_domain_guard_revision"]) == 2
        # A retry of the same request returns the same result and writes nothing.
        counts = {c: await db[c].count_documents({}) for c in ("tasks", "task_events", "care_assignment_proofs")}
        again = await call(LEAD, "POST", ASSIGN, json=first)
        assert again.status_code == 200 and again.json() == body
        # The same request id with a changed payload is not a retry.
        changed = await call(LEAD, "POST", ASSIGN, json={**first, "data": {**first["data"], "window_minutes_after": 45}})
        assert changed.status_code == 409
        assert {c: await db[c].count_documents({}) for c in counts} == counts
        # The receipt route answers under the reader's current authority.
        receipt = await call(LEAD, "GET", f"{ASSIGN}/assign-001",
                             params={"original_actor_id": "lead", "original_barn_id": BARN})
        assert receipt.status_code == 200 and receipt.json() == body
    _run(scenario)


def _shipped():
    """The module as it ships, in a private copy: the fixture's patches do not reach it."""
    import importlib.util
    spec = importlib.util.spec_from_file_location("_w1_shipped_copy", activation.__file__)
    fresh = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(fresh)
    return fresh


def test_new_assignments_ship_closed_and_the_limits_say_so():
    assert _shipped().CREATE_OPEN is False
    assert any("CREATE_OPEN" in limit for limit in activation.LIMITS)


def test_a_closed_create_claims_and_writes_nothing_and_old_receipts_still_read(_require_mongo, monkeypatch):
    async def scenario(db, call):
        assert await _activate(db) is None
        first = await _body(db)
        saved = await call(LEAD, "POST", ASSIGN, json=first)
        assert saved.status_code == 200, saved.text
        monkeypatch.setattr(activation, "CREATE_OPEN", False)
        await db.horses.insert_one({"id": "horse-2", "barn_id": BARN, "name": "Hazel"})
        kept = {c: await db[c].count_documents({}) for c in await db.list_collection_names()}
        horse = await db.horses.find_one({"id": "horse-2"})
        other = await _body(db, request_id="assign-002", horse_id="horse-2",
                            horse_source_version=editors.hay_horse_source_version(horse))
        other["context"]["subject_id"] = "horse-2"
        refused = await call(LEAD, "POST", ASSIGN, json=other)
        assert refused.status_code == 404 and refused.json()["detail"]["code"] == "editor_operation_unavailable"
        assert await db[commands.COLLECTION].count_documents({"request_id": "assign-002"}) == 0
        assert {c: await db[c].count_documents({}) for c in await db.list_collection_names()} == kept
        # A lost answer to the earlier save is still found, by the same request or by its receipt.
        again = await call(LEAD, "POST", ASSIGN, json=first)
        assert again.status_code == 200 and again.json() == saved.json()
        receipt = await call(LEAD, "GET", f"{ASSIGN}/assign-001",
                             params={"original_actor_id": "lead", "original_barn_id": BARN})
        assert receipt.status_code == 200 and receipt.json() == saved.json()
        # The same request while open is accepted, so the refusal above was the closed switch and nothing else.
        monkeypatch.setattr(activation, "CREATE_OPEN", True)
        opened = await call(LEAD, "POST", ASSIGN, json=other)
        assert opened.status_code == 200, opened.text
    _run(scenario)


def test_what_the_preview_shows_is_what_the_command_saves(_require_mongo):
    """Preview, send its command unchanged, then read it back: the same feedings, hay and author throughout."""
    async def scenario(db, call):
        from core import feed_schedule

        assert await _activate(db) is None
        await db.barns.insert_one({"id": BARN, "timezone": "America/Chicago"})
        sent = {**PRODUCER_INPUT, "hay_lbs": 2}   # as the setup screen sends a whole amount
        await db.onboarding_command_receipts.update_one(
            {"request_id": "save-meal-am"}, {"$set": {"fingerprint": _sha({"data": sent, "base_version": "new"})}})
        today = datetime.now(timezone.utc).date()
        read = f"/api/care/w1/horses/{HORSE}/instructions"
        preview = (await call(LEAD, "GET", f"{read}/{MEAL}/preview", params={
            "start": str(today + timedelta(days=2)), "end": str(today + timedelta(days=5)), "time": "07:00"})).json()
        assert preview["problems"] == [] and preview["can_start"] is True, preview
        assert len(preview["feedings"]) == 4
        assert await db[commands.COLLECTION].count_documents({}) == await db.tasks.count_documents({}) == 0
        command = preview["command"]
        saved = await call(LEAD, "POST", f"/api/editor-commands/{command['adapter']}/{command['action']}", json={
            "request_id": "from-preview", "base_version": command["base_version"], "context": command["context"],
            "original_scope": {"actor_id": "lead", "barn_id": BARN}, "data": command["data"]})
        assert saved.status_code == 200, saved.text
        planned = [f["scheduled_at"] for f in preview["feedings"]]
        tasks = await db.tasks.find({}).sort("scheduled_at", 1).to_list(20)
        assert [t["scheduled_at"] for t in tasks] == planned
        assert [(t["window_start"], t["window_end"]) for t in tasks] == [
            (f["window_start"], f["window_end"]) for f in preview["feedings"]]
        [row] = (await call(LEAD, "GET", read)).json()["meals"]
        assert row["state"] == "scheduled" and row["reason"]["code"] == "already_versioned"
        assert row["planned_until"] == preview["instruction"]["effective_until"]
        [version] = row["scheduled"]
        assert version["version_id"] == saved.json()["result"]["version_id"]
        assert version["hay"] == preview["instruction"]["hay"] == "2 lb Timothy"
        assert version["set_by"] == {"id": "lead", "name": "Lee Lead"}
        assert [f["scheduled_at"] for f in row["open_feedings"]] == planned
        assert {f["status"] for f in row["open_feedings"]} == {"scheduled"}
        horse = await db.horses.find_one({"id": HORSE})
        [meal] = (await feed_schedule.horse_feed_view(db, barn_id=BARN, horse=horse))["meals"]
        assert meal["ration"] is None and meal["care_instruction"]["state"] == "scheduled"
        assert meal["care_instruction"]["effective_until"] == preview["instruction"]["effective_until"]
        # Feedings planned for only part of it: the Feed tab says where they stop.
        await db.task_templates.update_one({}, {"$set": {"materialized_until": planned[1]}})
        [meal] = (await feed_schedule.horse_feed_view(db, barn_id=BARN, horse=horse))["meals"]
        assert meal["care_instruction"]["planned_until"] == planned[1]
    _run(scenario)


def test_a_second_assignment_for_the_same_horse_and_meal_writes_nothing(_require_mongo):
    async def scenario(db, call):
        assert await _activate(db) is None
        assert (await call(LEAD, "POST", ASSIGN, json=await _body(db))).status_code == 200
        before = {c: await db[c].count_documents({}) for c in ("tasks", "task_templates", "care_assignment_proofs")}
        second = await call(LEAD, "POST", ASSIGN, json=await _body(db, request_id="assign-002"))
        assert second.status_code == 200 and second.json() == {"state": "rejected"}
        assert {c: await db[c].count_documents({}) for c in before} == before
    _run(scenario)


W1_RECORDS = ("tasks", "task_events", "task_templates", "care_assignment_proofs", "care_instruction_versions",
              "care_instruction_selections", "care_instruction_bindings", "audit_log", "notifications")


async def _counts(db):
    return {c: await db[c].count_documents({}) for c in W1_RECORDS}


def _check(call, user, request_id, actor="lead"):
    return call(user, "GET", f"{ASSIGN}/{request_id}", params={"original_actor_id": actor, "original_barn_id": BARN})


def test_a_save_that_never_arrived_is_answered_and_a_late_copy_cannot_apply(_require_mongo):
    async def scenario(db, call):
        assert await _activate(db) is None
        asked = await _check(call, LEAD, "assign-001")
        assert asked.status_code == 200 and asked.json() == {"state": "rejected"}
        late = await call(LEAD, "POST", ASSIGN, json=await _body(db))
        assert late.status_code == 409
        assert set((await _counts(db)).values()) == {0}
        assert (await _check(call, LEAD, "assign-001")).json() == {"state": "rejected"}   # the same answer again
        again = await call(LEAD, "POST", ASSIGN, json=await _body(db, request_id="assign-002"))
        assert again.status_code == 200 and again.json()["state"] == "completed", again.text
    _run(scenario)


@pytest.mark.parametrize("module,step", [(w1, "stage_hay_assignment"), (commands, "guard_domain_operation")],
                         ids=["before-it-reads-its-claim", "after-it-reads-its-claim"])
def test_a_check_during_the_save_makes_that_save_write_nothing(_require_mongo, monkeypatch, module, step):
    """The check answers first, so the save still running must fail: never "nothing was saved" and then saved."""
    async def scenario(db, call):
        assert await _activate(db) is None
        real, answers = getattr(module, step), []

        async def checked_first(*args, **kwargs):
            if not answers:
                answers.append(None)   # the check itself takes this step too, once
                answers[0] = (await _check(call, LEAD, "assign-001")).json()
            return await real(*args, **kwargs)
        monkeypatch.setattr(module, step, checked_first)
        saved = await call(LEAD, "POST", ASSIGN, json=await _body(db))
        assert answers == [{"state": "rejected"}]
        assert saved.status_code == 200 and saved.json() == {"state": "rejected"}
        assert set((await _counts(db)).values()) == {0}
    _run(scenario)


def test_only_the_sender_settles_a_save(_require_mongo, monkeypatch):
    async def scenario(db, call):
        assert await _activate(db) is None
        body = await _body(db)
        await db.horses.update_one({"id": HORSE}, {"$set": {"name": "Renamed"}})   # so the save writes nothing

        async def not_yet(*args, **kwargs):
            return None
        with monkeypatch.context() as patch:
            patch.setattr(activation, "_close_unsaved", not_yet)
            assert (await call(LEAD, "POST", ASSIGN, json=body)).status_code == 409
        claim = {"request_id": "assign-001", "adapter": w1.ADAPTER}
        other = {**LEAD, "id": "other-lead", "full_name": "Olive Other"}
        assert (await _check(call, other, "assign-001")).status_code == 409
        assert (await db[commands.COLLECTION].find_one(claim))["state"] == "pending"
        assert (await _check(call, GROOM, "never-sent", actor="groom")).status_code == 409
        assert await db[commands.COLLECTION].count_documents({}) == 1
        # The same request id with other data settles nothing either.
        changed = {**body, "data": {**body["data"], "window_minutes_after": 45}}
        assert (await call(LEAD, "POST", ASSIGN, json=changed)).status_code == 409
        assert (await db[commands.COLLECTION].find_one(claim))["state"] == "pending"
        assert (await _check(call, LEAD, "assign-001")).json() == {"state": "rejected"}
    _run(scenario)


def test_a_saved_instruction_is_never_answered_as_not_saved(_require_mongo, monkeypatch):
    """The receipt cannot be read for a moment: the answer is "not known yet", and the next check finds the save."""
    async def scenario(db, call):
        assert await _activate(db) is None
        read = activation._saved_receipt

        async def unreadable(*args, **kwargs):
            raise RuntimeError("the store did not answer")
        with monkeypatch.context() as patch:
            patch.setattr(activation, "_saved_receipt", unreadable)
            saved = await call(LEAD, "POST", ASSIGN, json=await _body(db))
            assert saved.status_code == 409 and saved.json()["detail"]["code"] == "editor_receipt_pending"
        # The notice it owes was written with the save, so a lost answer never leaves the owners untold.
        [owed] = await db.care_hay_owner_notices.find({}).to_list(5)
        version = await db.care_instruction_versions.find_one({})
        claim = await db[commands.COLLECTION].find_one({"request_id": "assign-001"})
        assert (owed["_id"], owed["version_id"], owed["before_version_id"], owed["state"], owed["actor_id"]) == (
            claim["_id"], version["id"], None, "owed", "lead")
        assert activation._saved_receipt is read
        assert (await _check(call, LEAD, "assign-001")).json()["state"] == "completed"
    _run(scenario)


def test_the_owner_side_is_told_once_what_the_hay_is_and_what_it_was(_require_mongo):
    async def scenario(db, call):
        assert await _activate(db) is None
        await db.users.insert_one({"id": "owner-1", "role": "horse_owner", "barn_id": BARN, "full_name": "Ona Owner"})
        await db.horses.update_one({"id": HORSE}, {"$set": {"owner_id": "owner-1", "owner_ids": ["owner-1", "lead"]}})
        body = await _body(db)
        saved = await call(LEAD, "POST", ASSIGN, json=body)
        assert saved.status_code == 200 and saved.json()["state"] == "completed", saved.text
        await call(LEAD, "POST", ASSIGN, json=body)
        await _check(call, LEAD, "assign-001")
        [notice] = await db.notifications.find({}).to_list(10)   # once, and not to the person who set it
        zone = ZoneInfo("America/Chicago")
        first, last = (w1.utc(body["data"][k]).astimezone(zone) for k in ("effective_from", "effective_until"))
        assert notice["user_id"] == "owner-1" and notice["title"] == "Hay Instruction Set"
        now = datetime.now(timezone.utc).astimezone(zone)
        assert notice["summary"] == (
            f"Lee Lead set Juniper's morning hay on {now:%b} {now.day}. Before: no hay instruction. Now: 2 lb Timothy "
            f"at 7:00 AM, {first:%b} {first.day} to {last:%b} {last.day}.")
        assert (notice["link"], notice["link_label"], notice["category"]) == ("/owner/horses/horse-1", "Open Juniper", "care")
        [row] = (await call(LEAD, "GET", f"/api/care/w1/horses/{HORSE}/instructions")).json()["meals"]
        assert next(iter(row["current"] and [row["current"]] or row["scheduled"]))["owner_side"]["state"] == "told"
    _run(scenario)


def test_a_legacy_template_for_the_meal_holds_the_assignment(_require_mongo):
    async def scenario(db, call):
        assert await _activate(db) is None
        await db.task_templates.insert_one({"id": "legacy", "tenant_id": "default", "barn_id": BARN,
                                            "category": "feed", "feed_horse_id": HORSE, "feed_template_id": MEAL,
                                            "active": True})
        r = await call(LEAD, "POST", ASSIGN, json=await _body(db))
        assert r.status_code == 200 and r.json() == {"state": "rejected"}
        assert await db.tasks.count_documents({}) == 0 and await db.care_assignment_proofs.count_documents({}) == 0
    _run(scenario)


def test_the_unique_index_refuses_a_racing_legacy_template(_require_mongo):
    async def scenario(db, call):
        assert await _activate(db) is None
        assert (await call(LEAD, "POST", ASSIGN, json=await _body(db))).status_code == 200
        from pymongo.errors import DuplicateKeyError
        with pytest.raises(DuplicateKeyError):
            await db.task_templates.insert_one({"id": "legacy", "tenant_id": "default", "barn_id": BARN,
                                                "category": "feed", "feed_horse_id": HORSE,
                                                "feed_template_id": MEAL, "active": True})
    _run(scenario)


def test_unauthorized_or_stale_requests_claim_nothing(_require_mongo):
    async def scenario(db, call):
        assert await _activate(db) is None
        as_groom = await _body(db)
        as_groom["original_scope"]["actor_id"] = "groom"
        denied = await call(GROOM, "POST", ASSIGN, json=as_groom)
        assert denied.status_code == 403 and denied.json()["detail"]["code"] == "editor_operation_unavailable"
        old = await _body(db, as_of=(datetime.now(timezone.utc) - timedelta(hours=1)).isoformat())
        assert (await call(LEAD, "POST", ASSIGN, json=old)).status_code == 422
        for bad in ({"as_of": "2026-10-25T07:00:00"}, {"zone": "Mars/Olympus"},
                    {"horizon": (datetime.now(timezone.utc) + timedelta(days=30)).isoformat()}):
            r = await call(LEAD, "POST", ASSIGN, json=await _body(db, **bad))
            assert r.status_code == 422, (bad, r.text)
        wrong = await _body(db)
        wrong["context"]["record_id"] = "meal-pm"
        assert (await call(LEAD, "POST", ASSIGN, json=wrong)).status_code == 422
        assert await db[commands.COLLECTION].count_documents({}) == 0
    _run(scenario)


def test_a_changed_horse_aborts_the_transaction_with_no_records(_require_mongo):
    async def scenario(db, call):
        assert await _activate(db) is None
        body = await _body(db)
        await db.horses.update_one({"id": HORSE}, {"$set": {"name": "Renamed"}})
        r = await call(LEAD, "POST", ASSIGN, json=body)
        assert r.status_code == 200 and r.json() == {"state": "rejected"}
        for collection in ("tasks", "task_templates", "care_assignment_proofs", "care_instruction_bindings"):
            assert await db[collection].count_documents({}) == 0
        claim = await db[commands.COLLECTION].find_one({"adapter": w1.ADAPTER})
        # Nothing was committed, so the revision is still 0 and the sender's answer closed the claim.
        assert claim["state"] == "rejected" and int(claim["_domain_guard_revision"]) == 0
        assert claim["rejection_code"] == activation.NOT_SAVED
    _run(scenario)


def test_held_until_every_contract_is_met(_require_mongo, monkeypatch):
    async def scenario(db, call):
        assert await activation.bind(db, {}) == "switch_off"
        # No Identity bindings and no indexes yet.
        reason = await activation.bind(db, {activation.ENV: "1"})
        assert "a1_r1" in reason and "g2_uniqueness" in reason and not activation.active(db)
        held = await call(LEAD, "POST", ASSIGN, json=await _body(db))
        assert held.status_code == 404 and held.json()["detail"]["code"] == "editor_operation_unavailable"
        assert await db[commands.COLLECTION].count_documents({}) == 0
        # Today's real evidence: horse moves and departures do not yet participate.
        monkeypatch.setattr(activation, "PARTICIPANT_EVIDENCE",
                            {**ALL_PARTICIPANTS, "horse_move_release": None})
        reason = await _activate(db)
        assert reason.startswith("legacy_participants: Legacy writers not yet participating: horse_move_release")
        assert (await call(LEAD, "GET", "/api/care/w1/readiness")).status_code == 403  # barn role is not enough
        operator = {**LEAD, "platform_role": "super_admin"}
        # The role alone is not enough either: it needs an ok privileged session.
        assert (await call(operator, "GET", "/api/care/w1/readiness")).status_code == 403
        from core import privileged_session
        monkeypatch.setattr(privileged_session, "enforce", lambda user: None)
        monkeypatch.setattr(privileged_session, "touch_activity", lambda user: None)
        report = (await call(operator, "GET", "/api/care/w1/readiness")).json()
        assert report["active"] is False and report["contracts"]["a1_r1"]["satisfied"] is True
        assert report["limits"] == list(activation.LIMITS)
        assert report["limits"][0].startswith("Test horses only") and "14 days" in report["limits"][1]
        assert report["contracts"]["legacy_participants"]["satisfied"] is False
        assert set(report["contracts"]) == w1.READINESS_CONTRACTS
        assert (await call(GROOM, "GET", "/api/care/w1/readiness")).status_code == 403
    _run(scenario)


def test_the_real_module_evidence_is_complete_and_cites_its_change():
    # Reads a private copy of the module so the patched registries are untouched.
    import importlib.util
    import re
    spec = importlib.util.spec_from_file_location("_w1_evidence_copy", activation.__file__)
    fresh = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(fresh)
    for evidence in (fresh.PARTICIPANT_EVIDENCE, fresh.SOURCE_RETIREMENT_EVIDENCE):
        assert evidence and all(text and re.search(r"PR #\d+", text) for text in evidence.values())


def test_a_horse_move_leaves_a_real_w1_assignment_alone(_require_mongo):
    # The Horse lifecycle evidence, checked against records W1 actually wrote.
    from fastapi import HTTPException
    from core import horse_moves

    async def scenario(db, call):
        assert await _activate(db) is None
        result = (await call(LEAD, "POST", ASSIGN, json=await _body(db))).json()["result"]
        with pytest.raises(HTTPException) as held:
            await horse_moves.require_schedule_releasable(db, HORSE, BARN)
        assert held.value.status_code == 409 and held.value.detail["code"] == "care_assignment_held"
        before = await db.tasks.count_documents({w1.MARKER: result["binding_id"]})
        released = await horse_moves._release_schedule(db, HORSE, BARN, datetime.now(timezone.utc).isoformat())
        assert released.get("templates_held_for_care") == 1 and released["templates_retired"] == 0
        assert (await db.task_templates.find_one({"_id": result["template_id"]}))["active"] is True
        assert await db.tasks.count_documents({w1.MARKER: result["binding_id"]}) == before
    _run(scenario)


def test_attempt_ids_differ_per_transaction_and_reject_ended_views(_require_mongo):
    async def scenario(db, call):
        seen = []
        async with activation.transaction(db) as (session, view):
            for _ in range(2):
                async with session.start_transaction():
                    seen.append(activation.attempt_id(db, session, view))
        assert len(set(seen)) == 2
        with pytest.raises(RuntimeError):
            activation.attempt_id(db, session, view)
    _run(scenario)


def test_index_install_reports_existing_duplicates(_require_mongo):
    async def scenario(db, call):
        dup = {"tenant_id": "default", "barn_id": BARN, "category": "feed", "feed_horse_id": HORSE,
               "feed_template_id": MEAL}
        await db.task_templates.insert_many([{**dup, "id": "a"}, {**dup, "id": "b"}])
        assert await activation.install_indexes(db) == ["care_w1_feed_assignment_unique"]
    _run(scenario)


def _script():
    import importlib
    return importlib.import_module("scripts.care_w1_duplicate_check")


def test_the_duplicate_check_reads_only():
    import re
    from pathlib import Path
    source = (Path(__file__).resolve().parents[1] / "scripts" / "care_w1_duplicate_check.py").read_text()
    code = "\n".join(line for line in source.splitlines() if not line.lstrip().startswith("#"))
    code = re.sub(r'"""[\s\S]*?"""', "", code)
    for write in ("insert_", "update_", "delete_", "replace_", "create_index", "drop", "bulk_write",
                  "find_one_and", "rename", "$out", "$merge"):
        assert write not in code, write


def test_the_duplicate_check_finds_what_would_break_each_index(_require_mongo):
    async def scenario(db, call):
        clean = await _script().run(db)
        assert clean["all_would_build"] is True and clean["read_only"] is True
        assert {r["index"] for r in clean["indexes"]} == {
            "users_id_unique", "care_w1_feed_assignment_unique", "care_w1_occurrence_unique",
            "care_w1_binding_unique"}
        await db.users.insert_many([{"id": "lead", "role": "trainer"},  # duplicates the seeded lead
                                    {"role": "groom"}, {"id": None, "role": "groom"}])  # null ids collide
        dup = {"tenant_id": "default", "barn_id": BARN, "category": "feed", "feed_horse_id": HORSE,
               "feed_template_id": MEAL}
        await db.task_templates.insert_many([{**dup, "id": "a"}, {**dup, "id": "b"},
                                             {**dup, "id": "c", "category": "turnout"}])  # not covered
        report = await _script().run(db)
        by = {r["index"]: r for r in report["indexes"]}
        assert report["all_would_build"] is False
        assert by["users_id_unique"]["colliding_keys"] == 2
        assert {tuple(s["key"].items()) for s in by["users_id_unique"]["sample"]} == {(("id", "lead"),), (("id", None),)}
        assert by["care_w1_feed_assignment_unique"]["documents_in_collisions"] == 2
        assert by["care_w1_occurrence_unique"]["would_build"] is True
        # Nothing was written: no index created, documents unchanged.
        assert "users_id_unique" not in await db.users.index_information()
        assert await db.task_templates.count_documents({}) == 3
    _run(scenario)


def test_the_duplicate_check_needs_its_settings_and_hides_the_url(monkeypatch, capsys):
    monkeypatch.delenv("MONGO_URL", raising=False)
    assert _script().main() == 2
    assert "Nothing was read" in capsys.readouterr().err



class _DriverError(Exception):
    def __init__(self, *labels):
        self.labels = set(labels)

    def has_error_label(self, label):
        return label in self.labels


def test_only_a_driver_confirmed_abort_counts_as_aborted():
    assert activation._commit_outcome(_DriverError("TransientTransactionError")) == "aborted"
    assert activation._commit_outcome(_DriverError("UnknownTransactionCommitResult")) == "unknown"
    assert activation._commit_outcome(
        _DriverError("TransientTransactionError", "UnknownTransactionCommitResult")) == "unknown"
    assert activation._commit_outcome(asyncio.CancelledError()) == "unknown"
    assert activation._commit_outcome(TimeoutError()) == "unknown"


def test_transactions_use_snapshot_reads_and_majority_writes():
    assert activation.TRANSACTION_OPTIONS["read_concern"].level == "snapshot"
    assert activation.TRANSACTION_OPTIONS["write_concern"].document == {"w": "majority"}


def test_binding_twice_or_for_another_database_keeps_one_per_database(_require_mongo):
    async def scenario(db, call):
        assert await _activate(db) is None
        assert await activation.bind(db, {activation.ENV: "1"}) is None
        assert sum(1 for b in w1._W1_BINDINGS if b.database is db) == 1
        assert sum(1 for b in commands._DOMAIN_GUARD_BINDINGS if b.db is db) == 1
        other = db.client["es_w1_other_" + uuid.uuid4().hex[:8]]
        try:
            reason = await activation.bind(other, {activation.ENV: "1"})
            assert reason and not activation.active(other) and activation.active(db)
        finally:
            await db.client.drop_database(other.name)
    _run(scenario)
