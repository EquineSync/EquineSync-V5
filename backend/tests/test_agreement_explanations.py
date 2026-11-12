"""FF-30-R012: the agreement explanation cites the stored version and is a review aid, not legal advice.

Founder decision 27 Oct 2026 (row 17). The actual AI routes and parser on a real local replica set
(loopback); only the provider is replaced.
"""
import asyncio
import base64
from copy import deepcopy
import json
import uuid

import httpx
import pytest

from core import agreement_explanations as ae
from core import agreement_texts as texts
from core.agreement_text_receipts import ENVELOPE_FIELD
from core.mongo import mongo_client_kwargs
from services.ai_draft_extractor import normalize_draft_payload
from test_ai_draft_pipeline import app_for

ROOT = "/api/ai/agreement-explanations"
TEMPLATE = {"id": "t-1", "barn_id": "barn", "document_type": "general_liability_waiver", "version": 1,
            "status": "active", "workflow_kind": "provider_signature", "provider": "docusign",
            "provider_template_id": "ds-tmpl-1"}
WAIVER = "Riding is dangerous.\n\nWear a helmet at all times.\n\nThe barn may end this agreement with 30 days notice."
MANAGER = {"id": "manager", "barn_id": "barn", "role": "barn_manager", "email_verified": True}
OWNER = {"id": "owner", "barn_id": "barn", "role": "horse_owner", "email_verified": True}


class Extractor:
    def __init__(self):
        self.calls = []
        self.points = None

    async def extract(self, **kwargs):
        self.calls.append(deepcopy(kwargs))
        points = self.points or [
            {"paragraph_ids": ["p2"], "text": "You must wear a helmet whenever you ride.", "unclear": ["Does 'at all times' include groundwork?"]},
            {"paragraph_ids": ["p9"], "text": "An invented clause."},
            {"paragraph_ids": [], "text": "Uncited advice: you should sign."},
        ]
        return normalize_draft_payload({"agreement_explanation": {"points": points, "legal_advice": True, "signed": True}},
                                       source_type="agreement_explanation")


@pytest.fixture(autouse=True)
def environment(monkeypatch):
    monkeypatch.setenv("INPUT_RECOVERY_ENABLED", "true")
    monkeypatch.setenv("INPUT_RECOVERY_RETENTION_POLICY_ID", "test-only-not-production-authority")
    monkeypatch.setenv("INPUT_RECOVERY_ACTIVE_KEY_ID", "k1")
    monkeypatch.setenv("INPUT_RECOVERY_KEYRING_JSON", json.dumps({"k1": base64.b64encode(bytes(range(32))).decode()}))
    monkeypatch.setenv("AI_DAILY_JOB_LIMIT", "30")
    monkeypatch.setenv("AI_FEATURES", "agreement_explanation")


@pytest.fixture
def on_mongo(mongo_url, _require_mongo):
    from motor.motor_asyncio import AsyncIOMotorClient

    def run(scenario, user=MANAGER, extractor=None):
        async def go():
            client = AsyncIOMotorClient(mongo_url, serverSelectionTimeoutMS=5000, **mongo_client_kwargs(mongo_url))
            db = client["es_agreement_explain_test_" + uuid.uuid4().hex]
            try:
                await texts.ensure_indexes(db)
                await db.users.insert_many([deepcopy(MANAGER), deepcopy(OWNER)] + [
                    {"id": role, "barn_id": "barn", "role": role, "email_verified": True}
                    for role in ("parent", "rider", "trainer", "groom", "barn_owner", "working_student")])
                await db.barns.insert_one({"id": "barn", "status": "active"})
                await db.document_templates.insert_one(dict(TEMPLATE))
                version = await texts.add_version(db, template=TEMPLATE, text=WAIVER, created_by="manager",
                                                  expected_latest_version=0)
                ex = extractor or Extractor()
                app = app_for(db, user, extractor=ex)
                async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as api:
                    await scenario(db, api, ex, version)
            finally:
                await client.drop_database(db.name)
                client.close()
        asyncio.run(go())
    return run


async def prepare(api, version, request_id="explain-request-1", **changes):
    body = {"request_id": request_id, "version_id": version["id"], "sha256": version["sha256"], **changes}
    return await api.post(ROOT + "/prepare", json=body)


async def explained(api, version, **changes):
    made = await prepare(api, version, **changes)
    assert made.status_code == 201, made.text
    view = await api.get(ROOT + "/create-receipts/" + (changes.get("request_id") or "explain-request-1"))
    assert view.status_code == 200, view.text
    return made.json(), view.json()


def test_explanation_cites_the_stored_version_and_is_labelled_a_review_aid(on_mongo):
    async def scenario(db, api, extractor, version):
        made, view = await explained(api, version)
        assert made["label"] == "A review aid, not legal advice" == view["label"]
        assert view["review_aid"] is True and view["legal_advice"] is False and view["binding"] is False
        assert view["effects"] == [] and "legal_advice" in view["not_decided"] and "signature" in view["not_decided"]
        assert view["cites"] == {"version_id": version["id"], "template_id": "t-1", "version": 1, "sha256": version["sha256"],
                                 "document_type": "general_liability_waiver", "hash_verified": True}
        points = view["explanation"]["points"]
        assert [p["paragraph_ids"] for p in points] == [["p2"]]
        assert points[0]["quotes"] == [{"id": "p2", "text": "Wear a helmet at all times."}]
        assert view["explanation"]["dropped_uncited_points"] == 2
        assert "Uncited advice" not in json.dumps(view) and "invented" not in json.dumps(view)
        # Only the stored text, split into paragraphs, went to the provider.
        sent = json.loads(extractor.calls[0]["text"])
        assert [p["text"] for p in sent["paragraphs"]] == [b for b in WAIVER.split("\n\n")]
        assert sent["version"]["sha256"] == version["sha256"] and sent["label"] == ae.LABEL
    on_mongo(scenario)


def test_no_stored_version_means_no_explanation_and_nothing_sent(on_mongo):
    async def scenario(db, api, extractor, version):
        response = await prepare(api, {**version, "id": "agr_txt_missing"})
        assert response.status_code == 404 and "Nothing is explained" in response.json()["detail"]["message"]
        assert extractor.calls == [] and await db.ai_draft_jobs.count_documents({}) == 0
    on_mongo(scenario)


def test_a_version_that_fails_its_hash_is_refused_before_the_provider(on_mongo):
    async def scenario(db, api, extractor, version):
        await db[texts.COLLECTION].update_one({"id": version["id"]}, {"$set": {"text": WAIVER + " Extra."}})
        response = await prepare(api, version)
        assert response.status_code == 409 and response.json()["detail"]["code"] == "agreement_text_integrity_failed"
        assert extractor.calls == [] and await db.ai_draft_jobs.count_documents({}) == 0
    on_mongo(scenario)


def test_an_explanation_whose_version_later_fails_is_not_shown(on_mongo):
    async def scenario(db, api, extractor, version):
        made, _ = await explained(api, version)
        await db[texts.COLLECTION].update_one({"id": version["id"]}, {"$set": {"text": "Different words."}})
        view = await api.get(ROOT + "/jobs/" + made["job"]["id"])
        assert view.status_code == 409 and "helmet" not in view.text
    on_mongo(scenario)


def test_a_hash_other_than_the_one_shown_is_refused(on_mongo):
    async def scenario(db, api, extractor, version):
        response = await prepare(api, version, sha256="0" * 64)
        assert response.status_code == 409 and extractor.calls == []
    on_mongo(scenario)


def test_selected_paragraphs_only_and_unknown_ids_refused(on_mongo):
    async def scenario(db, api, extractor, version):
        assert (await prepare(api, version, paragraph_ids=["p9"])).status_code == 422
        assert (await prepare(api, version, request_id="explain-request-2", paragraph_ids=["p1", "p1"])).status_code == 422
        _, view = await explained(api, version, request_id="explain-request-3", paragraph_ids=["p2"])
        assert [p["id"] for p in json.loads(extractor.calls[0]["text"])["paragraphs"]] == ["p2"]
        assert view["explanation"]["points"][0]["paragraph_ids"] == ["p2"]
    on_mongo(scenario)


def test_too_long_to_explain_at_once_is_refused_not_cut(on_mongo):
    async def scenario(db, api, extractor, version):
        long_text = "\n\n".join(f"Clause {n}: " + "x" * 400 for n in range(60))
        v2 = await texts.add_version(db, template=TEMPLATE, text=long_text, created_by="manager", expected_latest_version=1)
        response = await prepare(api, v2)
        assert response.status_code == 422 and "Select fewer paragraphs" in response.json()["detail"]["message"]
        assert extractor.calls == []
    on_mongo(scenario)


def test_resend_replays_and_a_reused_request_id_for_another_version_is_refused(on_mongo):
    async def scenario(db, api, extractor, version):
        await explained(api, version)
        again = await prepare(api, version)
        assert again.status_code == 201 and again.json()["replayed"] is True and len(extractor.calls) == 1
        v2 = await texts.add_version(db, template=TEMPLATE, text=WAIVER + "\n\nNew.", created_by="manager",
                                     expected_latest_version=1)
        assert (await prepare(api, v2)).status_code == 409
    on_mongo(scenario)


def test_a_horse_owner_may_ask_only_about_a_version_their_request_carried(on_mongo):
    async def scenario(db, api, extractor, version):
        assert (await prepare(api, version)).status_code == 404  # no request of theirs carried it
        await db.document_requests.insert_one({
            "id": "r-1", "barn_id": "barn", "template_id": "t-1", "subject_user_id": "owner",
            ENVELOPE_FIELD: {"state": "recorded", **texts.reference(version), "recorded_at": "2026-10-27T00:00:00Z"}})
        _, view = await explained(api, version, request_id="owner-request-1")
        assert view["cites"]["version_id"] == version["id"]
    on_mongo(scenario, user=OWNER)


def test_another_owners_request_does_not_open_the_version(on_mongo):
    async def scenario(db, api, extractor, version):
        await db.document_requests.insert_one({
            "id": "r-2", "barn_id": "barn", "template_id": "t-1", "subject_user_id": "someone-else",
            ENVELOPE_FIELD: {"state": "recorded", **texts.reference(version)}})
        assert (await prepare(api, version)).status_code == 404 and extractor.calls == []
    on_mongo(scenario, user=OWNER)


def test_roles_outside_ai_drafting_get_nothing(on_mongo):
    async def scenario(db, api, extractor, version):
        assert (await prepare(api, version)).status_code == 403 and extractor.calls == []
    on_mongo(scenario, user={"id": "parent", "barn_id": "barn", "role": "parent", "email_verified": True})


def test_another_reader_cannot_open_the_explanation(on_mongo):
    async def scenario(db, api, extractor, version):
        made, _ = await explained(api, version)
        await db.users.insert_one({"id": "manager-2", "barn_id": "barn", "role": "barn_manager", "email_verified": True})
        other = app_for(db, {"id": "manager-2", "barn_id": "barn", "role": "barn_manager", "email_verified": True}, extractor=extractor)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=other), base_url="http://t") as api2:
            assert (await api2.get(ROOT + "/jobs/" + made["job"]["id"])).status_code == 404
    on_mongo(scenario)


def test_switch_off_answers_not_found(on_mongo, monkeypatch):
    async def scenario(db, api, extractor, version):
        monkeypatch.setenv("AI_FEATURES", "lane_registry")
        assert (await prepare(api, version)).status_code == 404
        assert (await api.get(ROOT + "/create-receipts/explain-request-1")).status_code == 404
        assert extractor.calls == []
    on_mongo(scenario)


def test_the_general_draft_list_and_create_route_never_carry_explanations(on_mongo):
    async def scenario(db, api, extractor, version):
        made, _ = await explained(api, version)
        listed = await api.get("/api/ai/draft-jobs")
        assert made["job"]["id"] not in listed.text
        direct = await api.post("/api/ai/draft-jobs", json={"source_type": "agreement_explanation", "source_text": WAIVER,
                                                            "requested_output": ae.OUTPUT})
        assert direct.status_code in (400, 403)
    on_mongo(scenario)


@pytest.mark.parametrize("change", [{"sha256": "0" * 64}, {"question": "A different question?"}])
def test_a_resend_with_another_hash_or_question_is_not_a_replay(on_mongo, change):
    async def scenario(db, api, extractor, version):
        await explained(api, version)
        response = await prepare(api, version, **change)
        assert response.status_code == 409 and "different explanation" in response.json()["detail"]["message"]
        assert len(extractor.calls) == 1
    on_mongo(scenario)


def test_the_general_ai_routes_never_open_an_explanation(on_mongo):
    async def scenario(db, api, extractor, version):
        made, _ = await explained(api, version)
        job_id = made["job"]["id"]
        assert (await api.get(f"/api/ai/draft-jobs/{job_id}")).status_code == 404
        assert (await api.get("/api/ai/draft-jobs/create-receipts/explain-request-1")).status_code == 404
        upload = await api.post("/api/ai/draft-jobs/upload-intents", json={
            "source_type": "agreement_explanation", "mime_type": "text/plain", "byte_size": 10, "filename": "a.txt"})
        assert upload.status_code in (403, 422) and "helmet" not in upload.text
    on_mongo(scenario)


def test_an_owner_removed_from_the_request_after_asking_can_no_longer_read_it(on_mongo):
    async def scenario(db, api, extractor, version):
        await db.document_requests.insert_one({
            "id": "r-1", "barn_id": "barn", "template_id": "t-1", "subject_user_id": "owner",
            ENVELOPE_FIELD: {"state": "recorded", **texts.reference(version)}})
        made, _ = await explained(api, version, request_id="owner-request-1")
        await db.document_requests.update_one({"id": "r-1"}, {"$set": {"subject_user_id": "someone-else"}})
        job_id = made["job"]["id"]
        assert (await api.get(ROOT + "/jobs/" + job_id)).status_code == 404
        assert (await api.get(ROOT + "/create-receipts/owner-request-1")).status_code == 404
        original = await api.get(f"/api/ai/draft-jobs/{job_id}/original-source")
        assert original.status_code == 404 and "helmet" not in original.text
    on_mongo(scenario, user=OWNER)


def test_an_existing_explanation_cannot_be_read_once_the_switch_is_off(on_mongo, monkeypatch):
    async def scenario(db, api, extractor, version):
        made, _ = await explained(api, version)
        monkeypatch.setenv("AI_FEATURES", "")
        assert (await api.get(ROOT + "/jobs/" + made["job"]["id"])).status_code == 404
        assert (await api.get(ROOT + "/create-receipts/explain-request-1")).status_code == 404
    on_mongo(scenario)


def test_a_repeated_citation_is_quoted_once_and_long_ids_are_refused(on_mongo):
    async def scenario(db, api, extractor, version):
        extractor.points = [{"paragraph_ids": ["p2", "p2"], "text": "Helmets."}]
        _, view = await explained(api, version)
        assert view["explanation"]["points"][0]["paragraph_ids"] == ["p2"]
        assert len(view["explanation"]["points"][0]["quotes"]) == 1
        assert (await prepare(api, version, request_id="explain-request-9", paragraph_ids=["p" * 40])).status_code == 422
    on_mongo(scenario)


async def carried_by(db, version, user_id, rid="r-party", field="required_signer_user_ids"):
    value = [user_id] if field != "subject_user_id" else user_id
    await db.document_requests.insert_one({
        "id": rid, "barn_id": "barn", "template_id": "t-1", field: value,
        ENVELOPE_FIELD: {"state": "recorded", **texts.reference(version)}})


def test_a_barn_owner_may_ask_as_management_does(on_mongo):
    # A facility owner is management (FD-2026-10-02-43), so they needn't be a party, as a manager needn't.
    async def scenario(db, api, extractor, version):
        assert (await prepare(api, version, request_id="owner-request-0")).status_code == 201
    on_mongo(scenario, user={"id": "barn_owner", "barn_id": "barn", "role": "barn_owner", "email_verified": True})


@pytest.mark.parametrize("role", ["trainer", "groom", "working_student"])
def test_any_ai_drafting_role_that_is_a_party_may_ask(on_mongo, role):
    # Founder decision 28 Oct 2026: explanations follow AI-drafting admission, not a role list here.
    async def scenario(db, api, extractor, version):
        assert (await prepare(api, version, request_id=f"{role}-request-0")).status_code == 404  # not a party yet
        await carried_by(db, version, role)
        _, view = await explained(api, version, request_id=f"{role}-request-1")
        assert view["cites"]["version_id"] == version["id"] and view["label"] == ae.LABEL
    on_mongo(scenario, user={"id": role, "barn_id": "barn", "role": role, "email_verified": True})


@pytest.mark.parametrize("role,field", [("parent", "guardian_user_ids"), ("rider", "subject_user_id")])
def test_parents_and_riders_who_are_parties_get_nothing_while_not_admitted_to_ai_drafting(on_mongo, role, field):
    from routes.ai_assistant import AI_DRAFT_ALLOWED_ROLES
    # Tripwire: admitting parents or riders to AI drafting must be a deliberate, reviewed change;
    # once admitted, the party rule above would let them ask, and this test would need updating.
    assert role not in AI_DRAFT_ALLOWED_ROLES

    async def scenario(db, api, extractor, version):
        await carried_by(db, version, role, field=field)
        assert (await prepare(api, version, request_id=f"{role}-request-1")).status_code == 403
        assert extractor.calls == []
    on_mongo(scenario, user={"id": role, "barn_id": "barn", "role": role, "email_verified": True})


def test_the_lane_lists_exactly_the_ai_drafting_roles():
    from core import ai_lanes
    lane = next(l for l in ai_lanes.registry()["lanes"] if l["id"] == "agreement_explanation")
    # Managers read any version; the others only as a party. No parent or rider.
    assert set(lane["roles"]) == {"admin", "barn_manager", "barn_owner", "trainer", "horse_owner", "groom", "working_student"}
