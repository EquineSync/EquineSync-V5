"""Real standalone-Mongo receipts, CAS, authority and interrupted effects."""
import asyncio
import os
from uuid import uuid4

import httpx
import pytest
from fastapi import FastAPI, APIRouter, HTTPException
from motor.motor_asyncio import AsyncIOMotorClient

from core import onboarding_commands as commands, recovery_onboarding as recovery, barn_scope, audit
from routes import onboarding, care, horses, backlog, invites
from test_input_recovery import _require_local_test_mongo, encrypted, config


def run_db(check):
    uri = os.environ["MONGO_URL"]; _require_local_test_mongo(uri)
    async def run():
        client = AsyncIOMotorClient(uri, directConnection=True, serverSelectionTimeoutMS=3000)
        name = "es_onboarding_recovery_" + uuid4().hex
        try: await check(client[name])
        finally: await client.drop_database(name); client.close()
    asyncio.run(run())


def actor():
    return {"id": "setup-author", "role": "barn_manager", "barn_id": "setup-barn", "full_name": "Synthetic Manager"}


def setup_app(db, user, *, mailer=None, active=None):
    async def get_user(): return user
    async def list_collection(name, query, sort_field=None): return await db[name].find(query, {"_id": 0}).to_list(1000)
    def clean(row): return {key: value for key, value in row.items() if key != "_id"}
    def new_id(): return uuid4().hex
    async def noop(*args, **kwargs): return {"status": "queued"}
    args = dict(db=db, get_current_user=get_user, list_collection=list_collection, clean=clean, new_id=new_id)
    app = FastAPI()
    app.include_router(onboarding.build_router(**args, require_setup_role=barn_scope.require_barn_management,
                                              roles=["barn_manager", "trainer", "groom", "horse_owner", "rider", "parent"]))
    app.include_router(care.build_router(**args))
    app.include_router(horses.build_router(**args, require_active_facility=active))
    app.include_router(backlog.build_router(db=db, get_current_user=get_user, new_id=new_id))
    app.include_router(invites.build_router(db=db, get_current_user=get_user, require_setup_role=barn_scope.require_barn_management,
        roles=["barn_manager", "trainer", "groom", "horse_owner", "rider", "parent"], role_labels={}, onboarding_steps=[],
        mailer_send=mailer or noop, track=noop, base_url_from_request=lambda request: "http://local.invalid",
        create_token=noop, hash_pwd=noop, verify_pwd=noop, user_safe=clean, client_meta=noop, issue_refresh_token=noop,
        jwt_exp_hours=1, new_id=new_id, include_public=False))
    return app


def body(data, request_id="request-0001", base_version="new"):
    return {"request_id": request_id, "base_version": base_version, "data": data}


@pytest.fixture(autouse=True)
def no_global_audit(monkeypatch):
    async def noop(**kwargs): return None
    monkeypatch.setattr(audit, "record", noop)


@pytest.mark.parametrize("adapter,subject,form", [
    ("onboarding_barn", "setup-barn", {"name": "raw unfinished"}),
    ("onboarding_crud", "inventory", {"quantity": "1."}),
    ("onboarding_operations", "location-share", {"title": "draft title"}),
    ("onboarding_records", "horses", {"age": "unknown"}),
    ("onboarding_staff", "setup-barn", {"email": "not yet valid"}),
])
def test_adapter_preserves_raw_editor_values_without_effect_or_confirmation(adapter, subject, form):
    context = {"adapter": adapter, "subject_id": subject, "record_id": None, "source_version": recovery.SOURCE_VERSION}
    asyncio.run(recovery.authorize(None, actor(), context))
    recovery.validate_payload(adapter, {"form": form, "baseVersion": "new"}, context)
    with pytest.raises(HTTPException): recovery.validate_payload(adapter, {"pendingCreate": {"request_id": "request-1", "approved": True}}, context)
    with pytest.raises(HTTPException): asyncio.run(recovery.authorize(None, {**actor(), "role": "rider"}, context))
    with pytest.raises(HTTPException): asyncio.run(recovery.authorize(None, actor(), {**context, "source_version": "old"}))


def test_adapter_rejects_wrong_subject_foreign_facility_and_deferred_imports():
    for context in [
        {"adapter": "onboarding_barn", "subject_id": "other"},
        {"adapter": "onboarding_crud", "subject_id": "schedules"},
        {"adapter": "onboarding_operations", "subject_id": "arena-schedule"},
        {"adapter": "onboarding_csv", "subject_id": "guardian_links"},
    ]:
        with pytest.raises(HTTPException): asyncio.run(recovery.authorize(None, actor(), {**context, "source_version": recovery.SOURCE_VERSION, "record_id": None}))
    with pytest.raises(HTTPException): recovery.validate_payload("onboarding_records", {"form": {"owner_id": "wrong"}}, {"subject_id": "owners"})


@pytest.mark.requires_mongo
@pytest.mark.parametrize("action,data,collection", [
    ("locations", {"type": "stall", "name": "Synthetic stall"}, "locations"),
    ("feed_templates", {"meal": "morning", "hay_lbs": 2}, "feed_templates"),
    ("inventory", {"category": "hay", "name": "Synthetic hay", "quantity": 2}, "inventory"),
    ("owners", {"full_name": "Synthetic Owner", "emergency_contact": "Emergency person", "billing_preferences": "invoice_check"}, "owners"),
    ("riders", {"full_name": "Synthetic Rider", "age": 15}, "riders"),
    ("stall-map", {"data": {"stall_id": "A1", "horse_name": "Synthetic Horse", "status": "occupied"}}, "stall_assignments"),
    ("pasture-schedule", {"data": {"pasture": "A", "status": "planned"}}, "pasture_schedules"),
    ("supply-inventory", {"data": {"name": "Synthetic Supply", "category": "hay", "quantity": 3}}, "supply_inventory_items"),
    ("equipment", {"data": {"name": "Synthetic Tack", "category": "tack", "condition": "good"}}, "equipment_items"),
])
def test_real_create_is_once_current_author_scoped_and_receipt_contains_no_input(_require_mongo, action, data, collection):
    async def check(db):
        user = actor(); app = setup_app(db, user)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            url = "/onboarding/commands/" + action
            replies = await asyncio.gather(client.post(url, json=body(data)), client.post(url, json=body(data)))
            assert all(reply.status_code == 200 for reply in replies), [r.text for r in replies]
            receipt = await client.get("/onboarding/receipts/" + action + "/request-0001")
            assert receipt.json()["state"] == "completed" and receipt.json()["result"]["id"]
            assert await db[collection].count_documents({}) == 1
            assert (await client.post(url, json=body(data))).json() == receipt.json()
            row = await db[collection].find_one({})
            if action == "owners": assert row["emergency_contact"] == data["emergency_contact"] and row["billing_preferences"] == data["billing_preferences"]
            if action == "riders": assert row["minor_status"] != "adult" and not row.get("account_user_id")
            claim = await db[commands.COLLECTION].find_one({})
            assert not any(field in claim for field in ("data", "form", "profile", "token_hash"))
            assert "Synthetic" not in str(claim)
            assert (await client.post(url, json=body({**data, "unexpected": True}))).status_code == 409
            user["id"] = "another-author"
            assert (await client.get("/onboarding/receipts/" + action + "/request-0001")).status_code == 404
            user.update(id="setup-author", barn_id="other")
            assert (await client.get("/onboarding/receipts/" + action + "/request-0001")).status_code == 404
            user.update(barn_id="setup-barn", disabled=True)
            assert (await client.post(url, json=body(data))).status_code == 403
    run_db(check)


@pytest.mark.requires_mongo
def test_barn_and_share_cas_preserve_unrelated_fields_and_reject_stale_source(_require_mongo):
    async def check(db):
        user = actor(); app = setup_app(db, user)
        # Lifespan already creates this index using its default name. The new
        # CAS must reuse it rather than fail on an equivalent alternate name.
        await db.barn_location_share_settings.create_index([("barn_id", 1)], unique=True)
        await db.barns.insert_one({"id": user["barn_id"], "profile_in_barns": True, "name": "Before", "quiet_hours_enabled": True, "quiet_hours_start": "22:00", "stripe_connect_account_id": "synthetic-provider-ref"})
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            for action, values in [("barn", {"name": "After"}), ("location-share", {"enabled": True, "title": "Reviewed title", "note": "Reviewed note"})]:
                source = (await client.get("/onboarding/sources/" + action)).json()
                assert "stripe_connect" not in str(source)
                saved = await client.post("/onboarding/commands/" + action, json=body(values, action + "-save", source["source_version"]))
                assert saved.status_code == 200, saved.text
                stale = await client.post("/onboarding/commands/" + action, json=body(values, action + "-stale", source["source_version"]))
                assert stale.status_code == 409 and stale.json()["detail"]["code"] == "onboarding_command_rejected"
            current = await db.barns.find_one({"id": user["barn_id"]})
            assert current["name"] == "After" and current["quiet_hours_enabled"] is True and current["quiet_hours_start"] == "22:00"
            assert current["stripe_connect_account_id"] == "synthetic-provider-ref"
            assert await db.barn_location_share_settings.count_documents({}) == 1
    run_db(check)


@pytest.mark.requires_mongo
def test_the_source_says_whether_a_zone_was_ever_saved(_require_mongo, monkeypatch):
    async def check(db):
        user = actor(); app = setup_app(db, user)
        await db.barns.insert_one({"id": user["barn_id"], "profile_in_barns": True, "name": "Original"})
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            bare = (await client.get("/onboarding/sources/barn")).json()["data"]
            assert (bare["timezone"], bare["timezone_stored"]) == ("America/New_York", False)     # the default, which is not a choice
            await db.barns.update_one({"id": user["barn_id"]}, {"$set": {"timezone": "America/New_York"}})
            saved = (await client.get("/onboarding/sources/barn")).json()["data"]
            assert (saved["timezone"], saved["timezone_stored"]) == ("America/New_York", True)
    run_db(check)


@pytest.mark.requires_mongo
@pytest.mark.parametrize("sent", [{"timezone": ""}, {}])
def test_only_a_zone_someone_submitted_is_written(_require_mongo, monkeypatch, sent):
    async def check(db):
        user = actor(); app = setup_app(db, user)
        await db.barns.insert_one({"id": user["barn_id"], "profile_in_barns": True, "name": "Original"})
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            source = (await client.get("/onboarding/sources/barn")).json()
            result = await client.post("/onboarding/commands/barn", json=body({"name": "Named", **sent}, base_version=source["source_version"]))
            assert result.status_code == 200, result.text
            saved = await db.barns.find_one({"id": user["barn_id"]})
            assert saved["name"] == "Named" and "timezone" not in saved                       # neither a blank nor the default
            await db.barns.update_one({"id": user["barn_id"]}, {"$set": {"timezone": "America/Chicago"}})
            source = (await client.get("/onboarding/sources/barn")).json()
            result = await client.post("/onboarding/commands/barn", json=body({"name": "Again", **sent}, "request-0002", source["source_version"]))
            assert result.status_code == 200, result.text
            assert (await db.barns.find_one({"id": user["barn_id"]}))["timezone"] == "America/Chicago"   # and a stored zone stays
            source = (await client.get("/onboarding/sources/barn")).json()
            chosen = await client.post("/onboarding/commands/barn", json=body({"name": "Chosen", "timezone": "America/Denver"}, "request-0003", source["source_version"]))
            assert chosen.status_code == 200, chosen.text
            assert (await db.barns.find_one({"id": user["barn_id"]}))["timezone"] == "America/Denver"
    run_db(check)


@pytest.mark.requires_mongo
@pytest.mark.parametrize("sent", [{"timezone": ""}, {}])
def test_a_save_that_moves_a_legacy_barn_keeps_its_zone(_require_mongo, monkeypatch, sent):
    async def check(db):
        user = actor(); app = setup_app(db, user)
        await db.barns.insert_one({"id": user["barn_id"], "name": "Original"})
        await db.barn.insert_one({"id": user["barn_id"], "timezone": "America/Chicago"})
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            source = (await client.get("/onboarding/sources/barn")).json()
            assert source["data"]["timezone_stored"] is True
            result = await client.post("/onboarding/commands/barn", json=body({"name": "Moved", **sent}, base_version=source["source_version"]))
            assert result.status_code == 200, result.text
        saved = await db.barns.find_one({"id": user["barn_id"]})
        assert saved["profile_in_barns"] is True and saved["timezone"] == "America/Chicago"
    run_db(check)


@pytest.mark.requires_mongo
def test_a_blank_stored_zone_reads_as_the_default_for_availability(_require_mongo, monkeypatch):
    from core import schedule_participant_availability as availability

    async def check(db):
        await db.barns.insert_one({"id": "blank", "profile_in_barns": True, "name": "Blank", "timezone": ""})
        assert (await availability._zone(db, "blank")).key == "America/New_York"
    run_db(check)


@pytest.mark.requires_mongo
def test_source_changed_after_preflight_is_held_without_overwrite(_require_mongo, monkeypatch):
    async def check(db):
        user = actor(); app = setup_app(db, user)
        await db.barns.insert_one({"id": user["barn_id"], "profile_in_barns": True, "name": "Original"})
        # Simulate the race at the persisted claim boundary, after preflight
        # but before the executor's exact snapshot is taken.
        class Claims:
            def __getattr__(self, key): return getattr(db[commands.COLLECTION], key)
            async def insert_one(self, document):
                await db.barns.update_one({"id": user["barn_id"]}, {"$set": {"name": "Concurrent edit"}})
                return await db[commands.COLLECTION].insert_one(document)
        class Wrapped:
            def __getitem__(self, key): return Claims() if key == commands.COLLECTION else db[key]
            def __getattr__(self, key): return getattr(db, key)
        app = setup_app(Wrapped(), user)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            source = (await client.get("/onboarding/sources/barn")).json()
            result = await client.post("/onboarding/commands/barn", json=body({"name": "Stale editor"}, base_version=source["source_version"]))
            assert result.status_code == 409
            assert (await db.barns.find_one({"id": user["barn_id"]}))["name"] == "Concurrent edit"
            receipt = await client.get("/onboarding/receipts/barn/request-0001")
            assert receipt.json()["state"] == "pending"
    run_db(check)


@pytest.mark.requires_mongo
def test_horse_current_owner_gate_and_active_facility_dependency_are_preserved(_require_mongo):
    async def check(db):
        user = actor(); state = {"active": False}
        async def active():
            if not state["active"]: raise HTTPException(403, "Facility inactive")
        app = setup_app(db, user, active=active)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            data = body({"name": "Synthetic Horse", "owner_id": "owner"})
            assert (await client.post("/onboarding/commands/horses", json=data)).status_code == 403
            state["active"] = True
            denied = await client.post("/onboarding/commands/horses", json=data)
            assert denied.status_code == 422 and denied.json()["detail"]["code"] == "onboarding_command_rejected"
            assert await db[commands.COLLECTION].count_documents({}) == 0
            await db.owners.insert_one({"id": "owner", "barn_id": user["barn_id"], "full_name": "Synthetic Owner"})
            saved = await client.post("/onboarding/commands/horses", json=data)
            assert saved.status_code == 200, saved.text
            assert (await db.horses.find_one({}))["owner_id"] == "owner"
    run_db(check)


@pytest.mark.requires_mongo
def test_partial_csv_lost_response_is_held_and_never_replays_inserted_rows(_require_mongo):
    async def check(db):
        user = actor(); calls = []
        class Rows:
            def __getattr__(self, key): return getattr(db.owners, key)
            async def insert_one(self, document):
                calls.append(document)
                if len(calls) == 2: raise RuntimeError("Simulated mid-batch connection loss")
                return await db.owners.insert_one(document)
        class Wrapped:
            def __getitem__(self, key): return Rows() if key == "owners" else db[key]
            def __getattr__(self, key): return Rows() if key == "owners" else getattr(db, key)
        app = setup_app(Wrapped(), user)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app, raise_app_exceptions=False), base_url="http://test") as client:
            preview = (await client.post("/onboarding/csv-preview", json={"kind": "owners", "csv_text": "full_name,email\nFirst,first@example.com\nSecond,second@example.com"})).json()
            data = body({"kind": "owners", "rows": preview["rows"], "reviewed": True}, base_version=preview["source_version"])
            response = await client.post("/onboarding/commands/csv-owners", json=data)
            assert response.status_code == 200
            assert response.json()["result"]["pending"] == 1
            assert await db.owners.count_documents({}) == 1
            assert (await client.get("/onboarding/receipts/csv-owners/request-0001")).json()["state"] == "completed"
            assert (await client.post("/onboarding/commands/csv-owners", json=data)).json()["result"]["pending"] == 1
            assert len(calls) == 2 and await db.owners.count_documents({}) == 1
    run_db(check)


@pytest.mark.requires_mongo
def test_invite_complete_receipt_is_content_free_and_does_not_claim_delivery(_require_mongo):
    async def check(db):
        user = actor(); sent = []
        async def mailer(**kwargs): sent.append(kwargs); return {"status": "queued", "id": "fake", "dev": True}
        app = setup_app(db, user, mailer=mailer)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            response = await client.post("/onboarding/commands/staff-invite", json=body({"email": "synthetic@example.com", "role": "groom"}))
            assert response.status_code == 200, response.text
            assert response.json()["result"]["mail_status"] == "queued"
            assert "token" not in response.text and "dev_accept_url" not in response.text and "synthetic@example.com" not in response.text
            assert len(sent) == 1
    run_db(check)


@pytest.mark.requires_mongo
@pytest.mark.parametrize("module_key,data", [
    ("stall-map", {"stall_id": "A1", "horse_name": "Synthetic Horse", "status": "occupied"}),
    ("pasture-schedule", {"pasture": "Synthetic Pasture", "status": "planned"}),
    ("supply-inventory", {"name": "Synthetic Supply", "category": "hay", "quantity": 1}),
    ("equipment", {"name": "Synthetic Saddle", "category": "tack", "condition": "good"}),
])
def test_barn_owner_four_operational_editors_allow_current_facility_only_without_payer_or_platform_escalation(_require_mongo, module_key, data):
    from core.permissions import STAFF_ROLES, can
    from routes.input_recovery import build_router as recovery_router
    async def check(db):
        user = {**actor(), "role": "barn_owner"}
        app = setup_app(db, user)
        app.include_router(recovery_router(db=db, get_current_user=lambda: user))
        collection = db[backlog.MODULES[module_key]["collection"]]
        await collection.insert_one({"id": "foreign", "barn_id": "other-barn", "data": data})
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            opened = await client.post("/recovery-drafts/open", json={"adapter": "onboarding_operations", "subject_id": module_key, "source_version": recovery.SOURCE_VERSION})
            assert opened.status_code == 200, opened.text
            saved = await client.post("/onboarding/commands/" + module_key, json=body({"data": data}))
            assert saved.status_code == 200 and saved.json()["state"] == "completed", saved.text
            resource_id = saved.json()["result"]["id"]
            listed = await client.get("/feature-modules/" + module_key)
            assert listed.status_code == 200, listed.text
            assert [row["id"] for row in listed.json()["records"]] == [resource_id]
            assert (await collection.find_one({"id": resource_id}))["barn_id"] == user["barn_id"]
            user["barn_id"] = "other-barn"
            assert (await client.get("/onboarding/receipts/" + module_key + "/request-0001")).status_code == 404
            other = await client.get("/feature-modules/" + module_key)
            assert [row["id"] for row in other.json()["records"]] == ["foreign"]
            user.update(barn_id="setup-barn", role="horse_owner", platform_role="super_admin")
            assert (await client.post("/onboarding/commands/" + module_key, json=body({"data": data}, request_id="new-owner-attempt"))).status_code == 403
            assert (await client.post("/feature-modules/" + module_key + "/records", json={"data": data})).status_code == 403
            assert (await client.get("/feature-modules/" + module_key)).status_code == 403
            assert (await client.get("/recovery-drafts/" + opened.json()["draft_id"])).status_code == 403
            assert await collection.count_documents({}) == 2
        # The fix does not redefine the shared staff cohort or authorize an
        # unrelated domain merely because the actor owns a facility.
        assert "barn_owner" not in STAFF_ROLES
        assert not can({"role": "barn_owner"}, "training:write")
    run_db(check)


@pytest.mark.requires_mongo
def test_csv_requires_fresh_exact_review_and_holds_minor_rows_without_mail(_require_mongo):
    async def check(db):
        user = actor(); app = setup_app(db, user)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            preview = (await client.post("/onboarding/csv-preview", json={"kind": "riders", "csv_text": "full_name,age\nAdult,34\nMinor,15\nUnknown,"})).json()
            data = {"kind": "riders", "rows": preview["rows"], "reviewed": True}
            wrong = await client.post("/onboarding/commands/csv-riders", json=body(data, base_version="wrong"))
            assert wrong.status_code == 409 and wrong.json()["detail"]["code"] == "onboarding_command_rejected"
            saved = await client.post("/onboarding/commands/csv-riders", json=body(data, base_version=preview["source_version"]))
            assert {k: saved.json()["result"][k] for k in ("created", "skipped", "held", "errors", "kind")} == {"created": 1, "skipped": 0, "held": 2, "errors": 0, "kind": "riders"}
            assert await db.riders.count_documents({}) == 1 and await db.invites.count_documents({}) == 0
            assert (await client.post("/onboarding/commands/csv-riders", json=body(data, base_version=preview["source_version"]))).json() == saved.json()
            user["role"] = "horse_owner"
            assert (await client.post("/onboarding/commands/csv-owners", json=body({"kind": "owners", "rows": [], "reviewed": True}))).status_code == 403
    run_db(check)


@pytest.mark.requires_mongo
@pytest.mark.parametrize("failure", ["mail", "receipt"])
def test_initial_invite_uncertain_send_or_acknowledgement_never_repeats_email(_require_mongo, failure):
    async def check(db):
        user = actor(); calls = []
        async def mailer(**kwargs):
            calls.append(kwargs)
            if failure == "mail": raise RuntimeError("Simulated provider response loss")
            return {"status": "queued", "id": "fake-mail", "dev": True}
        class Claims:
            def __getattr__(self, key): return getattr(db[commands.COLLECTION], key)
            async def update_one(self, *args, **kwargs): raise RuntimeError("Simulated receipt acknowledgement loss")
        class Wrapped:
            def __getitem__(self, key): return Claims() if key == commands.COLLECTION else db[key]
            def __getattr__(self, key): return getattr(db, key)
        app = setup_app(Wrapped() if failure == "receipt" else db, user, mailer=mailer)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app, raise_app_exceptions=False), base_url="http://test") as client:
            data = body({"email": "synthetic@example.com", "full_name": "Synthetic Invite", "role": "groom", "message": "Private message"})
            attempted = await client.post("/onboarding/commands/staff-invite", json=data)
            assert attempted.status_code == 500, attempted.text
            receipt = await client.get("/onboarding/receipts/staff-invite/request-0001")
            assert receipt.json()["state"] == "pending"
            assert (await client.post("/onboarding/commands/staff-invite", json=data)).json()["state"] == "pending"
            assert len(calls) == 1 and await db.invites.count_documents({}) == 1
            assert "token" not in receipt.text and "Private message" not in receipt.text
    run_db(check)


@pytest.mark.requires_mongo
def test_six_adapters_use_real_encrypted_recovery_without_saving_effects(_require_mongo):
    from routes.input_recovery import build_router
    async def check(db):
        user = actor(); app = FastAPI(); app.include_router(build_router(db=db, get_current_user=lambda: user))
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            variants = [("barn", user["barn_id"], {"form": {"name": "RAW CANARY"}}), ("crud", "inventory", {"form": {"quantity": "1."}}),
                        ("operations", "location-share", {"form": {"title": "RAW CANARY"}}), ("csv", "owners", {"csvText": "full_name\nRAW CANARY"}),
                        ("records", "riders", {"form": {"age": "unsure"}}), ("staff", user["barn_id"], {"form": {"email": "unfinished"}})]
            for kind, subject, payload in variants:
                opened = await client.post("/recovery-drafts/open", json={"adapter": "onboarding_" + kind, "subject_id": subject, "source_version": recovery.SOURCE_VERSION})
                assert opened.status_code == 200, opened.text
                opened = opened.json()
                assert (await client.put("/recovery-drafts/" + opened["draft_id"], json=encrypted(opened, payload))).status_code == 200
                user["role"] = "rider"
                assert (await client.get("/recovery-drafts/" + opened["draft_id"])).status_code == 403
                user["role"] = "barn_manager"
            assert await db[commands.COLLECTION].count_documents({}) == 0
            rows = await db.private_input_recovery.find({}).to_list(10)
            assert len(rows) == 6 and "RAW CANARY" not in str(rows)
            catalogue = await client.get("/recovery-drafts/catalogue")
            assert catalogue.status_code == 200
            assert {(r["adapter"], r["subject_id"]) for r in catalogue.json()["items"]} == {("onboarding_" + kind, subject) for kind, subject, _ in variants}
            assert not any(value in catalogue.text for value in ("RAW CANARY", "ciphertext", "key_b64", "wrapped_key", "unfinished"))
            user["id"] = "other-author"
            assert (await client.get("/recovery-drafts/catalogue")).json()["items"] == []
    run_db(check)
