"""FF-30-R012: agreement template text is stored as immutable, hashed versions (founder row 17)."""
import asyncio
from datetime import datetime
import hashlib
import pathlib
import uuid

import httpx
import pytest
from fastapi import FastAPI

from core import agreement_texts as texts
from core.mongo import mongo_client_kwargs

ON = {"AI_FEATURES": "lane_registry, agreement_explanation"}
MANAGER = {"id": "mgr-1", "role": "barn_manager", "barn_id": "barn"}
WAIVER = "1. Riding is dangerous.\n2. Wear a helmet.\n"


def template(tid="t-1", barn_id="barn", **extra):
    return {"id": tid, "barn_id": barn_id, "document_type": "general_liability_waiver", "version": 1,
            "status": "active", "provider_template_id": "ds-tmpl-1", "created_at": "2026-10-27T00:00:00+00:00", **extra}


@pytest.fixture
def on_mongo(mongo_url, _require_mongo, monkeypatch):
    from motor.motor_asyncio import AsyncIOMotorClient
    monkeypatch.setenv("AI_FEATURES", ON["AI_FEATURES"])

    def run(scenario, user=MANAGER):
        async def go():
            client = AsyncIOMotorClient(mongo_url, serverSelectionTimeoutMS=5000, **mongo_client_kwargs(mongo_url))
            db = client["es_agreement_texts_test_" + uuid.uuid4().hex]
            texts._indexed.discard(db.name)
            try:
                await texts.ensure_indexes(db)
                await db.document_templates.insert_many([template(), template("t-other", barn_id="other"),
                                                         template("t-archived", status="archived")])
                from routes.agreement_texts import build_router
                app = FastAPI()
                app.include_router(build_router(db=db, get_current_user=lambda: user), prefix="/api")
                async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as api:
                    await scenario(db, api)
            finally:
                await client.drop_database(db.name)
                client.close()
        asyncio.run(go())
    return run


async def add(api, text, expected, tid="t-1", supersede=None):
    body = {"text": text, "expected_latest_version": expected}
    if supersede:
        body["supersede_failed_version_id"] = supersede
    return await api.post(f"/api/document-signatures/templates/{tid}/texts", json=body)


def test_a_version_is_stored_with_its_hash_and_the_text_only_leaves_by_the_single_read(on_mongo):
    async def scenario(db, api):
        created = await add(api, WAIVER, 0)
        assert created.status_code == 201, created.text
        row = created.json()
        assert row["version"] == 1 and row["sha256"] == hashlib.sha256(WAIVER.encode()).hexdigest()
        assert row["hash_verified"] is True and row["provider_template_id"] == "ds-tmpl-1"
        assert row["created_by"] == "mgr-1" and "text" not in row
        assert created.headers["cache-control"] == "no-store, private"

        listed = (await api.get("/api/document-signatures/templates/t-1/texts")).json()
        assert [v["version"] for v in listed["versions"]] == [1] and "text" not in listed["versions"][0]

        read = (await api.get(f"/api/document-signatures/agreement-texts/{row['id']}")).json()
        assert read["text"] == WAIVER and read["hash_verified"] is True

        # The template row itself never carries the text.
        stored = await db.document_templates.find_one({"id": "t-1"}, {"_id": 0})
        assert stored == template()
        stored_row = await db[texts.COLLECTION].find_one({"id": row["id"]}, {"_id": 0})
        assert set(stored_row) >= {"template_id", "barn_id", "version", "text", "sha256", "created_by", "created_at"}
    on_mongo(scenario)


def test_changing_text_needs_a_new_version_and_old_versions_stay_byte_identical(on_mongo):
    async def scenario(db, api):
        v1 = (await add(api, WAIVER, 0)).json()
        before = await db[texts.COLLECTION].find_one({"id": v1["id"]})
        stale = await add(api, WAIVER + "3. Changed.\n", 0)
        assert stale.status_code == 409 and stale.json()["detail"]["code"] == "agreement_text_changed"
        same = await add(api, WAIVER, 1)
        assert same.status_code == 409 and same.json()["detail"]["code"] == "agreement_text_unchanged"
        v2 = await add(api, WAIVER + "3. Changed.\n", 1)
        assert v2.status_code == 201 and v2.json()["version"] == 2
        assert await db[texts.COLLECTION].find_one({"id": v1["id"]}) == before
        listed = (await api.get("/api/document-signatures/templates/t-1/texts")).json()["versions"]
        assert [v["version"] for v in listed] == [2, 1]
        assert (await texts.latest(db, barn_id="barn", template_id="t-1"))["id"] == v2.json()["id"]
    on_mongo(scenario)


@pytest.mark.parametrize("text,code", [("", 422), ("   \n", 422)])
def test_empty_text_is_refused(on_mongo, text, code):
    async def scenario(db, api):
        assert (await add(api, text, 0)).status_code == code
        assert await db[texts.COLLECTION].count_documents({}) == 0
    on_mongo(scenario)


def test_archived_template_takes_no_text(on_mongo):
    async def scenario(db, api):
        response = await add(api, WAIVER, 0, tid="t-archived")
        assert response.status_code == 409 and response.json()["detail"]["code"] == "template_archived"
    on_mongo(scenario)


def test_a_tampered_version_is_never_served(on_mongo):
    async def scenario(db, api):
        v1 = (await add(api, WAIVER, 0)).json()
        await db[texts.COLLECTION].update_one({"id": v1["id"]}, {"$set": {"text": WAIVER.replace("helmet", "hat")}})
        read = await api.get(f"/api/document-signatures/agreement-texts/{v1['id']}")
        assert read.status_code == 409 and read.json()["detail"]["code"] == "agreement_text_integrity_failed"
        assert "hat" not in read.text
        listed = (await api.get("/api/document-signatures/templates/t-1/texts")).json()["versions"]
        assert listed[0]["hash_verified"] is False and "text" not in listed[0]
        with pytest.raises(texts.AgreementTextError):
            await texts.latest(db, barn_id="barn", template_id="t-1")
    on_mongo(scenario)


@pytest.mark.parametrize("field,value", [("barn_id", "other"), ("template_id", "t-2"), ("version", 7),
                                         ("created_by", "someone-else"), ("provider_template_id", "ds-other")])
def test_moving_renumbering_or_reattributing_a_version_also_fails_its_check(on_mongo, field, value):
    async def scenario(db, api):
        v1 = (await add(api, WAIVER, 0)).json()
        await db[texts.COLLECTION].update_one({"id": v1["id"]}, {"$set": {field: value}})
        row = await db[texts.COLLECTION].find_one({"id": v1["id"]}, {"_id": 0})
        assert texts.intact(row) is False
        with pytest.raises(texts.AgreementTextError):
            await texts.get(db, barn_id=row["barn_id"], version_id=v1["id"])
    on_mongo(scenario)


def test_a_failed_newest_version_can_be_superseded_and_says_so(on_mongo):
    async def scenario(db, api):
        v1 = (await add(api, WAIVER, 0)).json()
        await db[texts.COLLECTION].update_one({"id": v1["id"]}, {"$set": {"text": "changed"}})
        assert (await add(api, "Replacement", 0, supersede=v1["id"])).status_code == 409  # must name the version seen
        unnamed = await add(api, WAIVER, 1)
        assert unnamed.status_code == 409 and unnamed.json()["detail"]["code"] == "agreement_text_integrity_failed"
        v2 = await add(api, WAIVER, 1, supersede=v1["id"])  # the original text again: v1 no longer verifies
        assert v2.status_code == 201, v2.text
        assert v2.json()["version"] == 2 and v2.json()["supersedes_failed_version_id"] == v1["id"]
        assert (await texts.latest(db, barn_id="barn", template_id="t-1"))["id"] == v2.json()["id"]
        audit_row = await db.audit_log.find_one({"action": "agreement_text.version_added",
                                                 "metadata.version_id": v2.json()["id"]})
        assert audit_row["metadata"]["supersedes_failed_version_id"] == v1["id"]
        assert WAIVER not in str(audit_row)
    on_mongo(scenario)


def test_naming_a_healthy_version_to_supersede_is_refused(on_mongo):
    async def scenario(db, api):
        v1 = (await add(api, WAIVER, 0)).json()
        response = await add(api, "Other text", 1, supersede=v1["id"])
        assert response.status_code == 409 and response.json()["detail"]["code"] == "agreement_text_not_failed"
        assert await db[texts.COLLECTION].count_documents({}) == 1
    on_mongo(scenario)


def test_a_newest_version_moved_to_another_barn_fails_and_does_not_lock_the_template(on_mongo):
    async def scenario(db, api):
        await add(api, WAIVER, 0)
        v2 = (await add(api, WAIVER + "more", 1)).json()
        await db[texts.COLLECTION].update_one({"id": v2["id"]}, {"$set": {"barn_id": "evil"}})
        with pytest.raises(texts.AgreementTextError):  # never falls back to v1
            await texts.latest(db, barn_id="barn", template_id="t-1")
        v3 = await add(api, "Fresh text", 2, supersede=v2["id"])
        assert v3.status_code == 201, v3.text
        assert v3.json()["version"] == 3 and v3.json()["supersedes_failed_version_id"] == v2["id"]
    on_mongo(scenario)


@pytest.mark.parametrize("change", [{"created_at": datetime(2026, 1, 1)}, {"version": "zz"}, {"version": True}])
def test_fields_tampered_to_other_types_fail_the_check_without_a_server_error(on_mongo, change):
    async def scenario(db, api):
        v1 = (await add(api, WAIVER, 0)).json()
        await db[texts.COLLECTION].update_one({"id": v1["id"]}, {"$set": change})
        listed = await api.get("/api/document-signatures/templates/t-1/texts")
        assert listed.status_code == 200 and listed.json()["versions"][0]["hash_verified"] is False
        read = await api.get(f"/api/document-signatures/agreement-texts/{v1['id']}")
        assert read.status_code == 409
        replaced = await add(api, "Replacement", 1, supersede=v1["id"])
        assert replaced.status_code == 201, replaced.text
        assert replaced.json()["version"] == 2
    on_mongo(scenario)


async def history(api):
    return (await api.get("/api/document-signatures/templates/t-1/texts")).json()


@pytest.mark.parametrize("change", [{"version": "x"}, {"version": True}, {"version": -1}, {"version": 0.5}, "unset"])
def test_no_tampered_version_number_hides_a_row_or_makes_an_older_one_newest(on_mongo, change):
    async def scenario(db, api):
        await add(api, WAIVER, 0)
        v2 = (await add(api, WAIVER + "more", 1)).json()
        update = {"$unset": {"version": ""}} if change == "unset" else {"$set": change}
        await db[texts.COLLECTION].update_one({"id": v2["id"]}, update)
        with pytest.raises(texts.AgreementTextError):  # never v1 in v2's place
            await texts.latest(db, barn_id="barn", template_id="t-1")
        state = await history(api)
        assert state["failing_version_ids"] == [v2["id"]]
        v3 = await add(api, "Fresh text", state["latest_version"], supersede=v2["id"])
        assert v3.status_code == 201, v3.text
        assert (await texts.latest(db, barn_id="barn", template_id="t-1"))["id"] == v3.json()["id"]
        assert (await history(api))["failing_version_ids"] == []
        follow = await add(api, "Later text", (await history(api))["latest_version"])
        assert follow.status_code == 201, follow.text
    on_mongo(scenario)


def test_a_renumbered_row_cannot_make_the_next_number_collide(on_mongo):
    async def scenario(db, api):
        v1 = (await add(api, WAIVER, 0)).json()
        v2 = (await add(api, WAIVER + "more", 1)).json()
        await db[texts.COLLECTION].update_one({"id": v1["id"]}, {"$set": {"version": 3}})
        await db[texts.COLLECTION].update_one({"id": v2["id"]}, {"$set": {"version": "x"}})
        state = await history(api)
        assert sorted(state["failing_version_ids"]) == sorted([v1["id"], v2["id"]])
        first = await add(api, "Fresh", state["latest_version"], supersede=v1["id"])
        assert first.status_code == 201 and first.json()["version"] == 4
        with pytest.raises(texts.AgreementTextError):  # v2 still fails and is not yet superseded
            await texts.latest(db, barn_id="barn", template_id="t-1")
        second = await add(api, "Fresh again", (await history(api))["latest_version"], supersede=v2["id"])
        assert second.status_code == 201 and second.json()["version"] == 5
        assert (await texts.latest(db, barn_id="barn", template_id="t-1"))["id"] == second.json()["id"]
    on_mongo(scenario)


@pytest.mark.parametrize("value", [3.0, "decimal", 2 ** 62, 2.5, float("nan"), float("inf")])
def test_other_numeric_versions_cannot_block_or_overflow_the_next_number(on_mongo, value):
    from bson.decimal128 import Decimal128

    async def scenario(db, api):
        await add(api, WAIVER, 0)
        v2 = (await add(api, WAIVER + "more", 1)).json()
        stored = Decimal128("3") if value == "decimal" else value
        await db[texts.COLLECTION].update_one({"id": v2["id"]}, {"$set": {"version": stored}})
        state = await history(api)
        assert state["failing_version_ids"] == [v2["id"]]
        replaced = await add(api, "Fresh", state["latest_version"], supersede=v2["id"])
        assert replaced.status_code == 201, replaced.text
        assert (await texts.latest(db, barn_id="barn", template_id="t-1"))["id"] == replaced.json()["id"]
    on_mongo(scenario)


def test_an_older_failed_version_blocks_use_until_it_is_superseded(on_mongo):
    async def scenario(db, api):
        v1 = (await add(api, WAIVER, 0)).json()
        v2 = (await add(api, WAIVER + "more", 1)).json()
        await db[texts.COLLECTION].update_one({"id": v1["id"]}, {"$set": {"text": "changed"}})
        with pytest.raises(texts.AgreementTextError):
            await texts.latest(db, barn_id="barn", template_id="t-1")
        # Superseding may restate the current text: the history is what was broken.
        again = await add(api, WAIVER + "more", 2, supersede=v1["id"])
        assert again.status_code == 201 and again.json()["supersedes_failed_version_id"] == v1["id"]
        assert (await texts.latest(db, barn_id="barn", template_id="t-1"))["id"] == again.json()["id"]
        assert (await api.get(f"/api/document-signatures/agreement-texts/{v2['id']}")).status_code == 200
    on_mongo(scenario)


def test_text_that_cannot_be_encoded_is_refused_not_a_server_error(on_mongo):
    async def scenario(db, api):
        response = await api.post("/api/document-signatures/templates/t-1/texts",
                                  content='{"text": "bad \\ud800 text", "expected_latest_version": 0}',
                                  headers={"Content-Type": "application/json"})
        assert response.status_code == 422 and response.json()["detail"][0]["type"] == "json_invalid"  # the parser gets there first
        assert await db[texts.COLLECTION].count_documents({}) == 0
    on_mongo(scenario)


def test_the_guard_behind_the_parser_still_refuses(on_mongo):
    async def scenario(db, api):
        with pytest.raises(texts.AgreementTextError) as caught:
            await texts.add_version(db, template={"id": "t-1", "barn_id": "barn-1"}, text="bad \ud800 text", created_by="admin-1", expected_latest_version=0)
        assert caught.value.code == "agreement_text_invalid" and await db[texts.COLLECTION].count_documents({}) == 0
    on_mongo(scenario)


def test_an_admin_may_add_and_read(on_mongo):
    async def scenario(db, api):
        row = (await add(api, WAIVER, 0)).json()
        assert row["created_by"] == "admin-1"
        assert (await api.get(f"/api/document-signatures/agreement-texts/{row['id']}")).json()["text"] == WAIVER
    on_mongo(scenario, user={"id": "admin-1", "role": "admin", "barn_id": "barn"})


def test_refusals_are_private_too(on_mongo):
    async def scenario(db, api):
        for response in (await api.get("/api/document-signatures/templates/nope/texts"),
                         await api.get("/api/document-signatures/agreement-texts/nope"),
                         await add(api, "x" * (texts.MAX_TEXT_CHARS + 1), 0)):
            assert response.status_code in (404, 422)
            assert response.headers["cache-control"] == "no-store, private"
            assert "xxxx" not in response.text
    on_mongo(scenario)


def test_a_tampered_newest_version_does_not_fall_back_to_an_older_one(on_mongo):
    async def scenario(db, api):
        await add(api, WAIVER, 0)
        v2 = (await add(api, WAIVER + "more", 1)).json()
        await db[texts.COLLECTION].update_one({"id": v2["id"]}, {"$set": {"sha256": "0" * 64}})
        with pytest.raises(texts.AgreementTextError):
            await texts.latest(db, barn_id="barn", template_id="t-1")
    on_mongo(scenario)


def test_concurrent_additions_cannot_both_become_the_same_version(on_mongo):
    async def scenario(db, api):
        tmpl = template()
        results = await asyncio.gather(*[
            texts.add_version(db, template=tmpl, text=f"text {n}", created_by="mgr-1", expected_latest_version=0)
            for n in range(4)], return_exceptions=True)
        won = [r for r in results if isinstance(r, dict)]
        lost = [r for r in results if isinstance(r, texts.AgreementTextError)]
        assert len(won) == 1 and len(lost) == 3 and all(e.code == "agreement_text_changed" for e in lost)
        assert await db[texts.COLLECTION].count_documents({"template_id": "t-1"}) == 1
    on_mongo(scenario)


def test_other_barns_templates_and_versions_are_not_found(on_mongo):
    async def scenario(db, api):
        assert (await add(api, WAIVER, 0, tid="t-other")).status_code == 404
        foreign = await texts.add_version(db, template=template("t-other", barn_id="other"), text=WAIVER,
                                          created_by="x", expected_latest_version=0)
        assert (await api.get(f"/api/document-signatures/agreement-texts/{foreign['id']}")).status_code == 404
        assert (await api.get("/api/document-signatures/templates/t-other/texts")).status_code == 404
    on_mongo(scenario)


# A barn owner isn't here: a facility owner is management (FD-2026-10-02-43), so they manage documents like a manager.
@pytest.mark.parametrize("role", ["trainer", "rider", "horse_owner", "parent", "groom"])
def test_only_document_managers_reach_agreement_text(on_mongo, role):
    async def scenario(db, api):
        assert (await add(api, WAIVER, 0)).status_code == 403
        assert (await api.get("/api/document-signatures/templates/t-1/texts")).status_code == 403
        assert await db[texts.COLLECTION].count_documents({}) == 0
    on_mongo(scenario, user={**MANAGER, "role": role})


@pytest.mark.parametrize("role", ["barn_manager", "rider"])
def test_every_route_is_404_while_the_switch_is_off(on_mongo, monkeypatch, role):
    async def scenario(db, api):
        monkeypatch.setenv("AI_FEATURES", "lane_registry")
        assert (await add(api, WAIVER, 0)).status_code == 404
        assert (await api.get("/api/document-signatures/templates/t-1/texts")).status_code == 404
        assert (await api.get("/api/document-signatures/agreement-texts/agr_txt_x")).status_code == 404
        monkeypatch.delenv("AI_FEATURES")
        assert (await add(api, WAIVER, 0)).status_code == 404
        assert await db[texts.COLLECTION].count_documents({}) == 0
    on_mongo(scenario, user={**MANAGER, "role": role})


@pytest.mark.parametrize("path", ["core/agreement_texts.py", "routes/agreement_texts.py"])
def test_the_store_never_updates_or_deletes_a_version(path):
    source = (pathlib.Path(__file__).resolve().parents[1] / path).read_text()
    for verb in ("update_one", "update_many", "replace_one", "delete_one", "delete_many", "find_one_and", "bulk_write"):
        assert verb not in source
