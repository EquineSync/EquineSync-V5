"""FF-30-R012: paperwork matches and gaps are a cited, uncertain-aware review aid."""
import asyncio
from datetime import datetime, timedelta, timezone
import uuid

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from core import paperwork_review as pr
from core.document_workflows import ACKNOWLEDGEMENT_DOCUMENT_TYPES, build_template_contract
from core.mongo import mongo_client_kwargs

NOW = datetime(2026, 10, 25, 12, tzinfo=timezone.utc)


def template(tid, document_type, version=1, status="active", barn_id="barn", **extra):
    return {"id": tid, "barn_id": barn_id, "document_type": document_type, "display_name": document_type.title(),
            "version": version, "status": status, "required_for_roles": ["rider", "horse_owner"],
            "requires_guardian_signature": False, "expires_after_days": None, **extra}


def request(rid, tid, document_type, status, subject="rider-1", barn_id="barn", **extra):
    return {"id": rid, "barn_id": barn_id, "template_id": tid, "document_type": document_type,
            "subject_user_id": subject, "status": status, "local_status": status,
            "updated_at": "2026-10-01T00:00:00+00:00", **extra}


@pytest.fixture
def on_mongo(mongo_url, _require_mongo):
    from motor.motor_asyncio import AsyncIOMotorClient

    def run(scenario):
        async def go():
            client = AsyncIOMotorClient(mongo_url, serverSelectionTimeoutMS=5000, **mongo_client_kwargs(mongo_url))
            db = client["es_paperwork_review_test_" + uuid.uuid4().hex]
            try:
                await db.users.insert_one({"id": "rider-1", "role": "rider", "barn_id": "barn", "minor_status": "adult"})
                await db.account_memberships.insert_one({"user_id": "rider-1", "barn_id": "barn", "role": "rider",
                                                         "membership_status": "active"})
                await scenario(db)
            finally:
                await client.drop_database(db.name)
                client.close()
        asyncio.run(go())
    return run


async def run_review(db, subject="rider-1"):
    before = {name: await db[name].count_documents({}) for name in await db.list_collection_names()}
    result = await pr.review(db, barn_id="barn", subject_user_id=subject, now=NOW)
    after = {name: await db[name].count_documents({}) for name in await db.list_collection_names()}
    assert before == after, "a review aid must not write"
    return result


def by_type(result):
    return {item["document_type"]: item for item in result["items"]}


@pytest.fixture
def manager_review(monkeypatch):
    from routes.paperwork_review import build_router

    class FixedClock(datetime):
        @classmethod
        def now(cls, tz=None):
            return NOW.astimezone(tz) if tz else NOW.replace(tzinfo=None)

    monkeypatch.setattr(pr, "datetime", FixedClock)

    async def get(db):
        manager = {"id": "manager", "role": "barn_manager", "barn_id": "barn"}
        app = FastAPI()
        app.include_router(build_router(db=db, get_current_user=lambda: manager), prefix="/api")
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            response = await client.get("/api/paperwork-review/rider-1")
        assert response.status_code == 200, response.text
        return by_type(response.json())

    return get


def test_each_requirement_is_matched_or_a_cited_gap(on_mongo):
    async def scenario(db):
        await db.document_templates.insert_many([
            template("t-waiver-1", "general_liability_waiver", version=1),     # still active, as the API leaves it
            template("t-waiver-2", "general_liability_waiver", version=2),
            template("t-media", "media_photo_release"),
            template("t-rules", "arena_facility_rules_acknowledgement"),
            template("t-lesson", "lesson_program_agreement"),
            template("t-vet", "emergency_vet_authorization"),
            template("t-trainer", "trainer_service_provider_agreement", required_for_roles=["trainer"]),
            template("t-draft", "boarding_facility_services_agreement", status="draft"),
            template("t-other-barn", "community_program_acknowledgement", barn_id="other"),
        ])
        await db.document_requests.insert_many([
            request("r-old", "t-waiver-1", "general_liability_waiver", "completed"),    # superseded
            request("r-media", "t-media", "media_photo_release", "completed"),         # match
            request("r-rules", "t-rules", "arena_facility_rules_acknowledgement", "viewed"),
            request("r-lesson", "t-lesson", "lesson_program_agreement", "declined"),
            request("r-not-mine", "t-vet", "emergency_vet_authorization", "completed", subject="someone-else"),
        ])
        result = await run_review(db)
        items = by_type(result)
        assert set(items) == {"general_liability_waiver", "media_photo_release", "arena_facility_rules_acknowledgement",
                              "lesson_program_agreement", "emergency_vet_authorization"}
        assert items["media_photo_release"]["finding"] == "match"
        waiver = items["general_liability_waiver"]
        assert (waiver["finding"], waiver["reason"]) == ("gap", "completed_only_on_superseded_version")
        assert waiver["template"] == {"id": "t-waiver-2", "version": 2} and waiver["superseded_versions"] == [1]
        assert [s["id"] for s in waiver["sources"] if s["kind"] == "document_template"] == ["t-waiver-2"]
        assert items["arena_facility_rules_acknowledgement"]["reason"] == "request_awaiting_completion"
        assert items["lesson_program_agreement"]["reason"] == "request_not_completed"
        assert items["emergency_vet_authorization"]["reason"] == "no_request"
        # Every finding cites its template version and the member's own requests only.
        for item in result["items"]:
            assert item["sources"][0] == {"kind": "document_template", **item["template"]}
            assert all(s["id"] != "r-not-mine" for s in item["sources"])
        assert [s["id"] for s in waiver["sources"] if s["kind"] == "document_request"] == ["r-old"]
        assert result["summary"] == {"required": 5, "matched": 1, "gaps": 4, "unsettled": 0, "with_uncertainty": 0}
        assert result["review_aid"] is True and result["binding"] is False and result["effects"] == []
        assert set(result["not_decided"]) >= {"acceptance", "eligibility", "signature", "waiver"}
    on_mongo(scenario)


def test_expiry_by_template_term_is_a_gap_and_unclear_dates_are_uncertain(on_mongo):
    async def scenario(db):
        await db.document_templates.insert_many([
            template("t-a", "general_liability_waiver"),
            template("t-b", "media_photo_release", expires_after_days=365),
            template("t-c", "emergency_vet_authorization", expires_after_days=365),
        ])
        await db.document_requests.insert_many([
            # A request's own expires_at has no stated meaning once completed.
            request("r-a", "t-a", "general_liability_waiver", "completed", expires_at="2026-10-01T00:00:00+00:00"),
            request("r-b", "t-b", "media_photo_release", "completed", provider_status_changed_at="2025-09-01T00:00:00Z"),
            {**request("r-c", "t-c", "emergency_vet_authorization", "completed"), "updated_at": None},
        ])
        items = by_type(await run_review(db))
        assert items["general_liability_waiver"]["finding"] == "match"
        assert items["general_liability_waiver"]["uncertain"] == ["request_expiry_date_passed_meaning_unsettled"]
        assert items["media_photo_release"]["reason"] == "completed_request_older_than_template_term"
        assert items["emergency_vet_authorization"]["finding"] == "match"
        assert items["emergency_vet_authorization"]["uncertain"] == ["completion_time_unknown_expiry_unsettled"]
    on_mongo(scenario)


@pytest.mark.parametrize("document_type,member_role,evidence,completed_on", [
    pytest.param("lesson_program_agreement", "rider", "signed_copy_verified", "2025-10-01", id="verified-lesson"),
    pytest.param("boarding_facility_services_agreement", "horse_owner", "signed_copy_verified", "2025-10-01",
                 id="verified-boarding"),
    pytest.param("boarding_facility_services_agreement", "horse_owner", "callback_only", "2025-10-01",
                 id="callback-only-boarding"),
    pytest.param("trainer_service_provider_agreement", "trainer", "signed_copy_verified", "2026-10-01",
                 id="recent-verified-trainer"),
])
def test_completed_agreement_without_a_recorded_term_reports_missing_term(
    on_mongo, manager_review, document_type, member_role, evidence, completed_on,
):
    async def scenario(db):
        await db.users.update_one({"id": "rider-1"}, {"$set": {"role": member_role}})
        await db.account_memberships.update_one({"user_id": "rider-1", "barn_id": "barn"},
                                                {"$set": {"role": member_role}})
        await db.document_templates.insert_one(build_template_contract(
            document_type, template_id="t-agreement", barn_id="barn", status="active",
        ))
        completed = datetime.fromisoformat(completed_on).replace(tzinfo=timezone.utc)
        completed_at = completed.isoformat()
        expires_at = (completed + timedelta(days=2)).date().isoformat()
        await db.document_requests.insert_one(request(
            "r-agreement", "t-agreement", document_type, "completed",
            updated_at=completed_at,
            provider_status_changed_at=completed_at,
            provider_completion_evidence=evidence,
            due_at=(completed + timedelta(days=1)).date().isoformat(),
            expires_at=expires_at,
        ))

        agreement = (await manager_review(db))[document_type]

        assert (agreement["finding"], agreement["reason"]) == ("match", "completed_on_current_version")
        expected_uncertainty = {"agreement_term_not_recorded", "request_expiry_date_passed_meaning_unsettled"}
        if evidence == "callback_only":
            expected_uncertainty.add("completion_evidence_callback_only")
        assert set(agreement["uncertain"]) == expected_uncertainty
        assert agreement["uncertainty_messages"]["agreement_term_not_recorded"] == "Term not recorded."
        assert agreement["sources"] == [
            {"kind": "document_template", "id": "t-agreement", "version": 1},
            {"kind": "document_request", "id": "r-agreement", "template_id": "t-agreement", "status": "completed",
             "updated_at": completed_at, "status_changed_at": completed_at, "expires_at": expires_at},
        ]

    on_mongo(scenario)


@pytest.mark.parametrize("days_since_completion,stored_days,expected_finding", [
    pytest.param(364, None, "match", id="before-yearly-renewal"),
    pytest.param(366, None, "gap", id="after-yearly-renewal"),
    pytest.param(366, 730, "match", id="within-stored-730-days"),
    pytest.param(731, 730, "gap", id="after-stored-730-days"),
])
def test_waiver_uses_yearly_default_in_ordinary_review(on_mongo, manager_review, days_since_completion,
                                                     stored_days, expected_finding):
    async def scenario(db):
        document_type = "general_liability_waiver"
        waiver_template = build_template_contract(
            document_type, template_id="t-waiver", barn_id="barn", status="active",
        )
        if stored_days is not None:
            # Exercise the existing reader with a stored duration.
            waiver_template["expires_after_days"] = stored_days
        other_template = build_template_contract(
            document_type, template_id="t-other-barn", barn_id="other", status="active", version=2,
        )
        other_template["expires_after_days"] = 730
        await db.document_templates.insert_many([waiver_template, other_template])
        completed_at = (NOW - timedelta(days=days_since_completion)).isoformat()
        await db.document_requests.insert_one(request(
            "r-waiver", "t-waiver", document_type, "completed",
            updated_at=completed_at,
            provider_status_changed_at=completed_at,
            provider_completion_evidence="signed_copy_verified",
        ))

        waiver = (await manager_review(db))[document_type]

        assert waiver["finding"] == expected_finding
        assert waiver["template"] == {"id": "t-waiver", "version": 1}
        assert waiver["uncertain"] == []

    on_mongo(scenario)


@pytest.mark.parametrize("legacy_days,unset_finding,override_days,override_finding", [
    pytest.param(None, "gap", 730, "match", id="catalog-default"),
    pytest.param(730, "match", 360, "gap", id="legacy-template-period"),
])
def test_barn_settings_and_registered_save_control_the_same_waiver_renewal(
    on_mongo, manager_review, monkeypatch, legacy_days, unset_finding, override_days, override_finding,
):
    from fastapi import Request

    from core import audit
    from core.active_barn import HEADER, apply_active_barn
    from core.permissions import require_setup_role
    from routes import onboarding

    async def ignore_profile_audit(**kwargs):
        pass

    monkeypatch.setattr(audit, "record", ignore_profile_audit)
    monkeypatch.setattr(audit, "record_denial", lambda *args: None)

    async def scenario(db):
        actor = {"id": "manager", "role": "barn_manager", "barn_id": "barn"}

        async def current_user(request: Request):
            user = dict(actor)
            await apply_active_barn(db, user, request.headers.get(HEADER))
            return user

        async def list_collection(name, query, sort_field=None):
            return await db[name].find(query, {"_id": 0}).to_list(100)

        app = FastAPI()
        app.include_router(onboarding.build_router(
            db=db, get_current_user=current_user, require_setup_role=require_setup_role,
            roles=["barn_manager", "rider"], list_collection=list_collection,
            clean=lambda row: {key: value for key, value in row.items() if key != "_id"},
            new_id=lambda: uuid.uuid4().hex,
        ), prefix="/api")
        await db.barns.insert_many([
            {"id": "barn", "name": "Synthetic Barn", "profile_in_barns": True},
            {"id": "other", "name": "Second Synthetic Barn", "profile_in_barns": True},
        ])
        document_type = "general_liability_waiver"
        waiver_template = build_template_contract(
            document_type, template_id="t-renewal", barn_id="barn", status="active",
        )
        if legacy_days is not None:
            waiver_template["expires_after_days"] = legacy_days
        await db.document_templates.insert_one(waiver_template)
        completed_at = (NOW - timedelta(days=366)).isoformat()
        await db.document_requests.insert_one(request(
            "r-renewal", "t-renewal", document_type, "completed",
            workflow_kind=waiver_template["workflow_kind"], provider=waiver_template["provider"],
            updated_at=completed_at, provider_status_changed_at=completed_at,
            provider_completion_evidence="signed_copy_verified",
        ))

        settings = "/api/barn"
        source = "/api/editor-sources/paperwork_renewal"
        save = "/api/editor-commands/paperwork_renewal/save"
        policy_field = "paperwork_renewal_days"
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            async def read_days():
                response = await client.get(settings)
                assert response.status_code == 200, response.text
                return response.json()[policy_field]

            def command(days, version, subject_id="barn", request_id="paperwork-renewal-reset"):
                return {
                    "request_id": request_id,
                    "base_version": version,
                    "context": {"subject_id": subject_id, "source_version": "everyday-editor:v1"},
                    "data": {policy_field: days},
                }

            assert await read_days() == 365
            assert policy_field not in await db.barns.find_one({"id": "barn"})
            assert (await manager_review(db))[document_type]["finding"] == unset_finding
            profile_save = await client.put(settings, json={"name": "Synthetic Barn"})
            assert profile_save.status_code == 200, profile_save.text
            assert policy_field not in await db.barns.find_one({"id": "barn"})
            assert (await manager_review(db))[document_type]["finding"] == unset_finding
            saved = await client.put(settings, json={"name": "Synthetic Barn", policy_field: 540})
            assert saved.status_code == 200, saved.text
            assert await read_days() == 540
            # Existing profile writers can omit the renewal setting.
            profile_save = await client.put(settings, json={"name": "Renamed Synthetic Barn"})
            assert profile_save.status_code == 200, profile_save.text
            assert await read_days() == 540
            assert (await manager_review(db))[document_type]["finding"] == "match"

            assert (await client.get(settings, headers={HEADER: "other"})).status_code == 403
            assert (await client.get(source, params={"subject_id": "other"})).status_code == 403
            current = await client.get(source, params={"subject_id": "barn"})
            assert current.status_code == 200, current.text
            version = current.json()["source_version"]
            foreign = command(365, version, subject_id="other", request_id="paperwork-renewal-foreign")
            assert (await client.post(save, json=foreign)).status_code == 403

            actor["role"] = "rider"
            assert (await client.put(settings, json={policy_field: 365})).status_code == 403
            assert (await client.get(source, params={"subject_id": "barn"})).status_code == 403
            refused = command(365, version, request_id="paperwork-renewal-rider")
            assert (await client.post(save, json=refused)).status_code == 403
            actor["role"] = "barn_manager"
            assert await read_days() == 540

            override = command(override_days, version, request_id="paperwork-renewal-override")
            saved = await client.post(save, json=override)
            assert saved.status_code == 200, saved.text
            assert saved.json()["state"] == "completed"
            assert await read_days() == override_days
            waiver = (await manager_review(db))[document_type]
            assert waiver["finding"] == override_finding
            assert waiver["template"] == {"id": "t-renewal", "version": 1}
            assert any(entry["id"] == "r-renewal" for entry in waiver["sources"])

            actor.update(id="other-manager", barn_id="other")
            assert await read_days() == 365
            actor.update(id="manager", barn_id="barn")
            current = await client.get(source, params={"subject_id": "barn"})
            assert current.status_code == 200, current.text
            reset = await client.post(save, json=command(365, current.json()["source_version"]))
            assert reset.status_code == 200, reset.text
            assert reset.json()["state"] == "completed"
            assert await read_days() == 365
            waiver = (await manager_review(db))[document_type]
            assert waiver["finding"] == "gap"
            assert waiver["template"] == {"id": "t-renewal", "version": 1}
            assert any(entry["id"] == "r-renewal" for entry in waiver["sources"])
            barn = await db.barns.find_one({"id": "barn"})
            assert barn["name"] == "Renamed Synthetic Barn"
            assert barn[policy_field] == 365
            persisted_template = await db.document_templates.find_one({"id": "t-renewal"})
            assert persisted_template["expires_after_days"] == waiver_template["expires_after_days"]
            actor.update(id="other-manager", barn_id="other")
            assert await read_days() == 365
            assert policy_field not in await db.barns.find_one({"id": "other"})

    on_mongo(scenario)


def test_registered_acknowledgement_templates_default_to_yearly_renewal():
    durations = {
        document_type: build_template_contract(
            document_type, template_id="t-acknowledgement", barn_id="barn", status="active",
        )["expires_after_days"]
        for document_type in ACKNOWLEDGEMENT_DOCUMENT_TYPES
    }
    assert durations == {
        "arena_facility_rules_acknowledgement": 365,
        "community_program_acknowledgement": 365,
        "onboarding_policy_acknowledgement": 365,
    }


def test_barn_renewal_applies_to_registered_acknowledgements_and_minor_waiver():
    # Exercise the matcher directly. Registered local completion has its own follow-up.
    document_types = (*ACKNOWLEDGEMENT_DOCUMENT_TYPES, "minor_participant_liability_waiver", "media_photo_release")
    completed_at = (NOW - timedelta(days=366)).isoformat()
    for document_type in document_types:
        registered = build_template_contract(document_type, template_id="t-renewal", barn_id="barn", status="active")
        registered["expires_after_days"] = 730
        completion = request(
            "r-renewal", "t-renewal", document_type, "completed", updated_at=completed_at,
            workflow_kind=registered["workflow_kind"], provider=registered["provider"],
        )
        args = ([registered], [completion], {"t-renewal": 1}, "adult", NOW)
        before = pr.match(*args)
        after = pr.match(*args, barn_renewal_days=365)
        assert before["finding"] == "match"
        assert after["sources"] == before["sources"]
        if document_type == "media_photo_release":
            assert after == before
        else:
            assert after["finding"] == "gap"


def test_paperwork_renewal_recovers_superseded_receipt_with_current_authority(on_mongo, monkeypatch):
    from core import audit, editor_commands, paperwork_renewal

    async def ignore_audit(**kwargs):
        pass

    monkeypatch.setattr(audit, "record", ignore_audit)
    monkeypatch.setattr(audit, "record_denial", lambda *args: None)

    async def scenario(db):
        from fastapi import APIRouter

        actor = {"id": "manager", "barn_id": "barn", "role": "barn_manager"}
        await db.barns.insert_one({"id": "barn", "name": "Synthetic Barn"})
        router = APIRouter()
        paperwork_renewal.register(router, db, lambda: dict(actor))
        app = FastAPI()
        app.include_router(router, prefix="/api")
        source = "/api/editor-sources/paperwork_renewal"
        save = "/api/editor-commands/paperwork_renewal/save"

        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            async def version():
                response = await client.get(source, params={"subject_id": "barn"})
                assert response.status_code == 200, response.text
                return response.json()["source_version"]

            original = {
                "request_id": "first-renewal-save", "base_version": await version(),
                "context": {"subject_id": "barn", "source_version": "everyday-editor:v1"},
                "data": {"paperwork_renewal_days": 730},
            }
            first = await client.post(save, json=original)
            assert first.status_code == 200, first.text
            key = editor_commands.identity(actor, "paperwork_renewal", "save", original["request_id"])
            await db[editor_commands.COLLECTION].update_one(
                key, {"$set": {"state": "pending"}, "$unset": {"result": "", "completed_at": ""}},
            )
            await db.paperwork_renewal_editor_effects.delete_one({"_id": key["_id"]})
            reset = {**original, "request_id": "yearly-renewal-save", "data": {"paperwork_renewal_days": 365}}
            assert (await client.post(save, json=reset)).status_code == 409
            assert (await client.post(save, json={**reset, "base_version": await version()})).status_code == 200

            receipt_url = f"{save}/{original['request_id']}"
            actor["role"] = "rider"
            assert (await client.get(receipt_url)).status_code == 403
            assert (await client.post(save, json=original)).status_code == 403
            actor["role"] = "barn_manager"
            assert (await client.get(receipt_url)).json() == first.json()
            assert (await client.post(save, json=original)).json() == first.json()
            barn = await db.barns.find_one({"id": "barn"})
            assert (barn["name"], barn["paperwork_renewal_days"]) == ("Synthetic Barn", 365)

    on_mongo(scenario)


def test_unknown_age_and_provider_attention_are_uncertain_not_guessed(on_mongo):
    async def scenario(db):
        await db.users.update_one({"id": "rider-1"}, {"$unset": {"minor_status": ""}})
        await db.document_templates.insert_many([
            template("t-minor", "minor_participant_liability_waiver", requires_guardian_signature=True),
            template("t-media", "media_photo_release"),
        ])
        await db.document_requests.insert_one(request("r-media", "t-media", "media_photo_release", "provider_attention"))
        result = await run_review(db)
        items = by_type(result)
        assert result["subject_age_known"] is False and "age_unknown" in result["uncertain"]
        assert items["minor_participant_liability_waiver"]["uncertain"] == ["age_unknown_guardian_requirement_unsettled"]
        assert items["media_photo_release"]["uncertain"] == ["request_status_needs_attention"]
        assert items["media_photo_release"]["finding"] == "gap"
        assert result["summary"]["with_uncertainty"] == 2
    on_mongo(scenario)


def test_template_versions_decide_supersession_not_template_rows(on_mongo):
    async def scenario(db):
        await db.document_templates.insert_many([
            # Two active rows at the same current version (nothing makes versions unique).
            template("t-w-a", "general_liability_waiver", created_at="2026-09-01"),
            template("t-w-b", "general_liability_waiver", created_at="2026-10-01"),
            # A completion on a higher draft version cannot be called superseded.
            template("t-m-1", "media_photo_release"),
            template("t-m-2", "media_photo_release", version=2, status="draft"),
            template("t-v", "emergency_vet_authorization"),
        ])
        await db.document_requests.insert_many([
            request("r-w", "t-w-a", "general_liability_waiver", "completed"),
            request("r-m", "t-m-2", "media_photo_release", "completed"),
            request("r-v", "t-gone", "emergency_vet_authorization", "completed"),
        ])
        items = by_type(await run_review(db))
        waiver = items["general_liability_waiver"]
        assert waiver["finding"] == "match" and waiver["uncertain"] == ["several_active_templates_at_current_version"]
        assert waiver["template"]["id"] == "t-w-b"
        assert {s["id"] for s in waiver["sources"] if s["kind"] == "document_template"} == {"t-w-a", "t-w-b"}
        assert (items["media_photo_release"]["finding"], items["media_photo_release"]["reason"]) == (
            "unsettled", "completed_on_another_template_at_or_above_current_version")
        assert (items["emergency_vet_authorization"]["finding"], items["emergency_vet_authorization"]["reason"]) == (
            "unsettled", "completed_on_template_of_unknown_version")
    on_mongo(scenario)


def test_pending_request_past_its_expiry_date_is_a_gap(on_mongo):
    async def scenario(db):
        await db.document_templates.insert_many([template("t-a", "general_liability_waiver"),
                                                 template("t-b", "media_photo_release")])
        await db.document_requests.insert_many([
            request("r-a", "t-a", "general_liability_waiver", "sent", expires_at="2026-10-01T00:00:00+00:00"),
            request("r-b", "t-b", "media_photo_release", "sent", expires_at="2026-12-01T00:00:00+00:00"),
        ])
        items = by_type(await run_review(db))
        assert items["general_liability_waiver"]["reason"] == "request_past_its_expiry_date"
        assert items["media_photo_release"]["reason"] == "request_awaiting_completion"
    on_mongo(scenario)


def test_student_profile_requests_and_every_role_count(on_mongo):
    async def scenario(db):
        await db.users.update_one({"id": "rider-1"}, {"$set": {"student_profile_id": "sp-1", "minor_status": "minor_13_to_17"}})
        await db.account_memberships.insert_one({"user_id": "rider-1", "barn_id": "barn", "role": "horse_owner_extra",
                                                 "membership_status": "active"})
        await db.document_templates.insert_many([
            template("t-minor", "minor_participant_liability_waiver", requires_guardian_signature=True),
            template("t-extra", "boarding_facility_services_agreement", required_for_roles=["horse_owner_extra"]),
            template("t-other", "trainer_service_provider_agreement", required_for_roles=["trainer"]),
        ])
        await db.document_requests.insert_many([
            {**request("r-minor", "t-minor", "minor_participant_liability_waiver", "completed", subject=None),
             "subject_student_profile_id": "sp-1"},
            {**request("r-other-student", "t-extra", "boarding_facility_services_agreement", "completed", subject=None),
             "subject_student_profile_id": "sp-2"},
        ])
        result = await run_review(db)
        items = by_type(result)
        assert result["subject_roles"] == ["horse_owner_extra", "rider"]
        assert set(items) == {"minor_participant_liability_waiver", "boarding_facility_services_agreement"}
        assert items["minor_participant_liability_waiver"]["finding"] == "match"
        assert items["boarding_facility_services_agreement"]["reason"] == "no_request"
    on_mongo(scenario)


def test_no_active_templates_is_reported_not_read_as_complete(on_mongo):
    async def scenario(db):
        await db.document_templates.insert_one(template("t-draft", "general_liability_waiver", status="draft"))
        result = await run_review(db)
        assert result["items"] == [] and "no_active_templates_in_barn" in result["uncertain"]
    on_mongo(scenario)


@pytest.mark.parametrize("change", ["not_member", "membership_ended", "other_barn", "account_suspended"])
def test_only_a_current_member_of_this_barn_can_be_reviewed(on_mongo, change):
    async def scenario(db):
        if change == "not_member":
            await db.account_memberships.delete_many({})
        elif change == "membership_ended":
            await db.account_memberships.update_one({"user_id": "rider-1"}, {"$set": {"membership_status": "ended"}})
        elif change == "other_barn":
            await db.account_memberships.update_one({"user_id": "rider-1"}, {"$set": {"barn_id": "other"}})
        else:
            await db.users.update_one({"id": "rider-1"}, {"$set": {"account_status": "suspended"}})
        assert await run_review(db) is None
    on_mongo(scenario)


def _api(user, result):
    from routes.paperwork_review import build_router
    calls = []

    async def fake_review(db, **kwargs):
        calls.append(kwargs)
        return result

    import routes.paperwork_review as module
    app = FastAPI()
    app.include_router(build_router(db=object(), get_current_user=lambda: user), prefix="/api")
    return TestClient(app), calls, module, fake_review


# A barn owner isn't here: a facility owner is management (FD-2026-10-02-43), so they review as a manager does.
@pytest.mark.parametrize("role", ["groom", "rider", "horse_owner", "trainer"])
def test_only_document_managers_may_review(monkeypatch, role):
    client, calls, module, fake = _api({"id": "u", "role": role, "barn_id": "barn"}, {"items": []})
    monkeypatch.setattr(module, "review", fake)
    assert client.get("/api/paperwork-review/rider-1").status_code == 403
    assert calls == []


def test_manager_review_is_scoped_to_their_barn_private_and_404s_for_non_members(monkeypatch):
    client, calls, module, fake = _api({"id": "m", "role": "barn_manager", "barn_id": "barn"}, {"items": []})
    monkeypatch.setattr(module, "review", fake)
    response = client.get("/api/paperwork-review/rider-1")
    assert response.status_code == 200 and response.headers["cache-control"] == "no-store, private"
    assert calls == [{"barn_id": "barn", "subject_user_id": "rider-1"}]

    async def none(db, **kwargs):
        return None
    monkeypatch.setattr(module, "review", none)
    assert client.get("/api/paperwork-review/stranger").status_code == 404
