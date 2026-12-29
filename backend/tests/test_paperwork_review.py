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
# An emergency vet authorization names its horse and the horse's ownership period (no transfer stamp yet).
VET_FORM = {"authorization_horse_id": "horse-1", "owner_period": [None, None]}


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
                # The horse rider-1's emergency vet authorization is for: that form covers one horse (#1588).
                await db.horses.insert_one({"id": "horse-1", "barn_id": "barn", "name": "Comet", "owner_id": "rider-1"})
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
            {**request("r-c", "t-c", "emergency_vet_authorization", "completed", **VET_FORM), "updated_at": None},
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
        if expected_finding == "gap":
            assert waiver["reason"] == "completed_request_older_than_template_term"
        assert waiver["template"] == {"id": "t-waiver", "version": 1}
        assert waiver["uncertain"] == []

    on_mongo(scenario)


def test_legacy_null_waiver_period_uses_cited_yearly_default(on_mongo, manager_review):
    async def scenario(db):
        document_type = "general_liability_waiver"
        await db.barns.insert_one({"id": "barn", "name": "Synthetic Barn"})
        registered = build_template_contract(document_type, template_id="t-legacy", barn_id="barn", status="active")
        registered["expires_after_days"] = None
        await db.document_templates.insert_one(registered)
        recent = (NOW - timedelta(days=364)).isoformat()
        await db.document_requests.insert_one(request(
            "r-legacy", "t-legacy", document_type, "completed", updated_at=recent,
            provider_status_changed_at=recent, provider_completion_evidence="signed_copy_verified",
            workflow_kind=registered["workflow_kind"], provider=registered["provider"],
        ))
        assert (await manager_review(db))[document_type]["finding"] == "match"

        due = (NOW - timedelta(days=365)).isoformat()
        await db.document_requests.update_one({"id": "r-legacy"}, {"$set": {
            "updated_at": due, "provider_status_changed_at": due,
        }})
        waiver = (await manager_review(db))[document_type]
        assert waiver["finding"] == "gap"
        assert waiver["sources"] == [
            {"kind": "document_template", "id": "t-legacy", "version": 1},
            {"kind": "document_request", "id": "r-legacy", "template_id": "t-legacy", "status": "completed",
             "updated_at": due, "status_changed_at": due, "expires_at": None},
        ]
        assert "paperwork_renewal_days" not in await db.barns.find_one({"id": "barn"})
        assert waiver["reason"] == "completed_request_older_than_yearly_default"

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

    monkeypatch.setenv("COMMS_FEATURES", "paperwork_renewal")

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
            initial_waiver = (await manager_review(db))[document_type]
            assert initial_waiver["finding"] == unset_finding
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
            assert waiver["sources"] == initial_waiver["sources"]
            if override_finding == "gap":
                assert waiver["reason"] == "completed_request_older_than_barn_renewal_interval"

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

    monkeypatch.setenv("COMMS_FEATURES", "paperwork_renewal")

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


@pytest.fixture
def renewal_settings_app(monkeypatch, manager_review):
    from fastapi import Request

    from core import audit
    from core.active_barn import HEADER, apply_active_barn
    from core.permissions import require_setup_role
    from routes import onboarding, paperwork_review

    async def ignore_audit(**kwargs):
        pass

    monkeypatch.setattr(audit, "record", ignore_audit)

    def build(db, actors, *, include_recovery=False):
        async def current_user(request: Request):
            actor = dict(actors[request.headers["X-Test-Actor"]])
            await apply_active_barn(db, actor, request.headers.get(HEADER))
            return actor

        async def list_collection(name, query, sort_field=None):
            return await db[name].find(query, {"_id": 0}).to_list(100)

        app = FastAPI()
        app.include_router(onboarding.build_router(
            db=db, get_current_user=current_user, require_setup_role=require_setup_role,
            roles=["barn_manager", "rider"], list_collection=list_collection,
            clean=lambda row: {key: value for key, value in row.items() if key != "_id"},
            new_id=lambda: uuid.uuid4().hex,
        ), prefix="/api")
        app.include_router(paperwork_review.build_router(db=db, get_current_user=current_user), prefix="/api")
        if include_recovery:
            from routes import input_recovery

            app.include_router(input_recovery.build_router(db=db, get_current_user=current_user), prefix="/api")
        return httpx.ASGITransport(app=app, raise_app_exceptions=False)

    return build


RENEWAL_SOURCE = "/api/editor-sources/paperwork_renewal"
RENEWAL_SAVE = "/api/editor-commands/paperwork_renewal/save"
WAIVER_TYPE = "general_liability_waiver"


def renewal_command(request_id, source, days):
    return {
        "request_id": request_id, "base_version": source,
        "context": {"subject_id": "barn", "source_version": "everyday-editor:v1"},
        "data": {"paperwork_renewal_days": days},
    }


async def renewal_source(client):
    response = await client.get(RENEWAL_SOURCE, params={"subject_id": "barn"})
    assert response.status_code == 200, response.text
    return response.json()["source_version"]


async def seed_renewal_waiver(db, barn_id, rider_id, template_id, request_id):
    registered = build_template_contract(WAIVER_TYPE, template_id=template_id, barn_id=barn_id, status="active")
    await db.document_templates.insert_one(registered)
    completed = (NOW - timedelta(days=366)).isoformat()
    await db.document_requests.insert_one(request(
        request_id, template_id, WAIVER_TYPE, "completed", subject=rider_id, barn_id=barn_id,
        workflow_kind=registered["workflow_kind"], provider=registered["provider"],
        updated_at=completed, provider_status_changed_at=completed, provider_completion_evidence="signed_copy_verified",
    ))


async def reviewed_waiver(client, rider_id):
    response = await client.get(f"/api/paperwork-review/{rider_id}")
    assert response.status_code == 200, response.text
    return by_type(response.json())[WAIVER_TYPE]


@pytest.mark.parametrize("combined", [
    pytest.param(False, id="interval-only"),
    pytest.param(True, id="combined-with-concurrent-profile-edit"),
])
def test_legacy_profile_and_renewal_put_preserve_other_settings(
    on_mongo, renewal_settings_app, monkeypatch, combined,
):
    from core.active_barn import HEADER

    monkeypatch.setenv("COMMS_FEATURES", "paperwork_renewal")

    async def scenario(db):
        platform = {"id": "barn", "status": "active", "profile_in_barns": False}
        legacy = {"id": "barn", "name": "Legacy Barn", "timezone": "America/Chicago", "contact_email": "barn@example.test"}
        home = "acct_owner_manager"
        await db.barns.insert_many([platform.copy(), {"id": home, "account_type": "individual_owner", "status": "active"}])
        await db.barn.insert_one(legacy.copy())
        await db.account_memberships.insert_one({
            "user_id": "manager", "barn_id": "barn", "account_type": "facility",
            "role": "barn_manager", "membership_status": "active",
        })
        actor = {"id": "manager", "role": "horse_owner", "barn_id": home, "workspace": "private"}
        transport = renewal_settings_app(db, {"manager": actor})
        headers = {"X-Test-Actor": "manager", HEADER: "barn"}
        async with httpx.AsyncClient(transport=transport, base_url="http://test", headers=headers) as client:
            base = await renewal_source(client)
            payload = {"paperwork_renewal_days": 730}
            if combined:
                payload["name"] = "Renamed Barn"
                concurrent = []
                interleaved = False
                collection_type = type(db.barn)
                original_find = collection_type.find_one

                async def interleave_profile_edit(collection, *args, **kwargs):
                    nonlocal interleaved
                    snapshot = await original_find(collection, *args, **kwargs)
                    if collection.full_name == db.barn.full_name and snapshot and not interleaved:
                        # Let a normal profile save migrate the barn after this request read the legacy profile.
                        interleaved = True
                        concurrent.append(await client.put("/api/barn", json={
                            "name": legacy["name"], "contact_email": legacy["contact_email"], "timezone": "America/Denver",
                        }))
                    return snapshot

                monkeypatch.setattr(collection_type, "find_one", interleave_profile_edit)

            response = await client.put("/api/barn", json=payload)
            if combined:
                monkeypatch.setattr(collection_type, "find_one", original_find)
            stored = await db.barns.find_one({"id": "barn"}, {"_id": 0})
            assert await db.barn.find_one({"id": "barn"}, {"_id": 0}) == legacy
            assert "paperwork_renewal_days" not in await db.barns.find_one({"id": home})
            if not combined:
                assert response.status_code == 200, response.text
                assert response.json()["name"] == legacy["name"]
                assert stored.pop("paperwork_renewal_revision")
                assert stored == {**platform, "paperwork_renewal_days": 730}
                assert await renewal_source(client) != base
            else:
                assert len(concurrent) == 1 and concurrent[0].status_code == 200
                assert stored["timezone"] == "America/Denver"
                assert stored["contact_email"] == legacy["contact_email"]
                assert stored["profile_in_barns"] is True
                if response.status_code == 409:
                    assert stored["name"] == legacy["name"]
                    assert "paperwork_renewal_days" not in stored
                else:
                    assert response.status_code == 200, response.text
                    assert (stored["name"], stored["paperwork_renewal_days"]) == ("Renamed Barn", 730)

    on_mongo(scenario)


@pytest.mark.parametrize("write_unknown", [
    pytest.param(False, id="cas-lost"),
    pytest.param(True, id="write-unknown"),
])
def test_paperwork_renewal_persists_concurrent_save_outcome(on_mongo, renewal_settings_app, monkeypatch, write_unknown):
    from pymongo.errors import AutoReconnect

    from core import editor_commands

    monkeypatch.setenv("COMMS_FEATURES", "paperwork_renewal")

    async def scenario(db):
        actors = {name: {"id": name, "barn_id": "barn", "role": "barn_manager"} for name in ("winner", "loser")}
        await db.barns.insert_one({"id": "barn", "name": "Synthetic Barn", "paperwork_renewal_days": 365})
        transport = renewal_settings_app(db, actors)
        paused, resume = asyncio.Event(), asyncio.Event()
        attempts, matches = [], {}
        collection_type = type(db.barns)
        update_one = collection_type.update_one

        async def scheduled_update(collection, query, update, *args, **kwargs):
            days = update.get("$set", {}).get("paperwork_renewal_days")
            if collection.full_name != db.barns.full_name or days is None:
                return await update_one(collection, query, update, *args, **kwargs)
            attempts.append(days)
            if days == 540:
                paused.set()
                await resume.wait()
                if write_unknown:
                    raise AutoReconnect("Synthetic interruption awaiting the write result")
            result = await update_one(collection, query, update, *args, **kwargs)
            assert result.acknowledged
            matches[days] = result.matched_count
            return result

        monkeypatch.setattr(collection_type, "update_one", scheduled_update)
        async with (
            httpx.AsyncClient(transport=transport, base_url="http://test", headers={"X-Test-Actor": "winner"}) as winner,
            httpx.AsyncClient(transport=transport, base_url="http://test", headers={"X-Test-Actor": "loser"}) as loser,
        ):
            base = await renewal_source(winner)
            assert await renewal_source(loser) == base
            losing = renewal_command("losing-renewal-save", base, 540)
            key = editor_commands.identity(actors["loser"], "paperwork_renewal", "save", losing["request_id"])
            task = asyncio.create_task(loser.post(RENEWAL_SAVE, json=losing))
            try:
                await asyncio.wait_for(paused.wait(), timeout=10)
                claimed = await db[editor_commands.COLLECTION].find_one(key)
                assert claimed["state"] == "pending"
                won = await winner.post(RENEWAL_SAVE, json=renewal_command("winning-renewal-save", base, 730))
                assert won.status_code == 200 and won.json()["state"] == "completed", won.text
            finally:
                resume.set()
                lost = await asyncio.wait_for(task, timeout=10)

            receipt = await db[editor_commands.COLLECTION].find_one(key)
            replay = await loser.post(RENEWAL_SAVE, json=losing)
            read = await loser.get(f'{RENEWAL_SAVE}/{losing["request_id"]}')
            saved = await db.barns.find_one({"id": "barn"})
            assert (saved["name"], saved["paperwork_renewal_days"]) == ("Synthetic Barn", 730)
            assert matches == ({730: 1} if write_unknown else {730: 1, 540: 0})
            assert attempts == [540, 730]
            assert "result" not in receipt
            assert read.status_code == 200 and replay.status_code in (200, 409)
            replay_receipt = replay.json() if replay.status_code == 200 else replay.json()["detail"]
            assert replay_receipt == read.json()
            expected = "pending" if write_unknown else "rejected"
            assert (receipt["state"], replay_receipt["state"]) == (expected, expected), lost.text
            if not write_unknown:
                assert receipt["rejection_code"] == replay_receipt["rejection_code"] == "module_action_not_applied"
                assert replay_receipt["request_id"] == losing["request_id"]
                assert replay_receipt["requires_source_review"] is True
                assert "result" not in replay_receipt and "rejection_code" not in won.json()
                assert lost.status_code == 200, lost.text
                assert lost.json() == replay_receipt

    on_mongo(scenario)


def test_paperwork_renewal_recovers_receipt_after_committed_write_loses_acknowledgement(
    on_mongo, renewal_settings_app, monkeypatch,
):
    from pymongo.errors import AutoReconnect

    from core import editor_commands, paperwork_renewal

    monkeypatch.setenv("COMMS_FEATURES", "paperwork_renewal")

    async def scenario(db):
        actor = {"id": "manager", "role": "barn_manager", "barn_id": "barn"}
        await db.barns.insert_one({"id": "barn", "name": "Synthetic Barn", "paperwork_renewal_days": 365})
        transport = renewal_settings_app(db, {"manager": actor})
        collection_type = type(db.barns)
        update_one = collection_type.update_one
        matches = []

        async def lose_acknowledgement(collection, query, update, *args, **kwargs):
            result = await update_one(collection, query, update, *args, **kwargs)
            if collection.full_name == db.barns.full_name and paperwork_renewal.COMMAND_FIELD in update.get("$set", {}):
                assert result.acknowledged and result.matched_count == 1
                matches.append(result.matched_count)
                raise AutoReconnect("Synthetic interruption after the real barn update")
            return result

        monkeypatch.setattr(collection_type, "update_one", lose_acknowledgement)
        async with httpx.AsyncClient(transport=transport, base_url="http://test", headers={"X-Test-Actor": "manager"}) as client:
            command = renewal_command("renewal-save-lost-ack", await renewal_source(client), 730)
            identity = editor_commands.identity(actor, "paperwork_renewal", "save", command["request_id"])
            interrupted = await client.post(RENEWAL_SAVE, json=command)
            assert interrupted.status_code == 500, interrupted.text

            stored = await db.barns.find_one({"id": "barn"})
            assert stored["paperwork_renewal_days"] == 730
            marker = stored[paperwork_renewal.COMMAND_FIELD]
            assert marker["_id"] == identity["_id"]
            assert marker["result"] == {"ok": True, "status": "saved", "source_version": await renewal_source(client)}
            receipts = db[editor_commands.COLLECTION]
            claimed = await receipts.find_one(identity)
            assert claimed["state"] == "pending" and "result" not in claimed
            assert await db.paperwork_renewal_editor_effects.find_one({"_id": identity["_id"]}) is None

            receipt = await client.get(f'{RENEWAL_SAVE}/{command["request_id"]}')
            replay = await client.post(RENEWAL_SAVE, json=command)
            assert receipt.status_code == replay.status_code == 200
            assert receipt.json() == replay.json() == {
                "state": "completed", "request_id": command["request_id"], "adapter": "paperwork_renewal",
                "action": "save", "result": marker["result"],
            }
            saved = await receipts.find_one(identity)
            assert (saved["state"], saved["result"]) == ("completed", marker["result"])
            assert await receipts.count_documents({"barn_id": "barn", "adapter": "paperwork_renewal"}) == 1
            assert matches == [1]
            assert await db.barns.find_one({"id": "barn"}) == stored

    on_mongo(scenario)


def test_paperwork_renewal_off_refuses_new_saves_and_preserves_policy_and_receipts(
    on_mongo, renewal_settings_app, monkeypatch,
):
    from core import editor_commands

    async def scenario(db):
        actor = {"id": "manager", "role": "barn_manager", "barn_id": "barn"}
        await db.barns.insert_one({"id": "barn", "name": "Synthetic Barn", "profile_in_barns": True})
        await seed_renewal_waiver(db, "barn", "rider-1", "t-renewal", "r-renewal")
        transport = renewal_settings_app(db, {"manager": actor})
        async with httpx.AsyncClient(transport=transport, base_url="http://test", headers={"X-Test-Actor": "manager"}) as client:
            monkeypatch.setenv("COMMS_FEATURES", "paperwork_renewal")
            first = renewal_command("enabled-renewal-save", await renewal_source(client), 730)
            saved = await client.post(RENEWAL_SAVE, json=first)
            assert saved.status_code == 200 and saved.json()["state"] == "completed", saved.text
            before = await reviewed_waiver(client, "rider-1")
            assert before["finding"] == "match"
            disabled = renewal_command("disabled-renewal-save", await renewal_source(client), 365)

            monkeypatch.delenv("COMMS_FEATURES")
            source = await client.get(RENEWAL_SOURCE, params={"subject_id": "barn"})
            assert source.status_code == 404, source.text
            profile_read = await client.get("/api/barn")
            assert profile_read.status_code == 200 and profile_read.json()["paperwork_renewal_enabled"] is False
            old_receipt = await client.get(f'{RENEWAL_SAVE}/{first["request_id"]}')
            assert old_receipt.status_code == 200 and old_receipt.json() == saved.json(), old_receipt.text
            registered = await client.post(RENEWAL_SAVE, json=disabled)
            ordinary = await client.put("/api/barn", json={"paperwork_renewal_days": 540})
            profile = await client.put("/api/barn", json={"name": "Renamed Synthetic Barn"})
            assert profile.status_code == 200 and profile.json()["name"] == "Renamed Synthetic Barn", profile.text
            assert all(400 <= response.status_code < 500 for response in (ordinary, registered)), (
                ordinary.status_code, registered.status_code,
            )
            barn = await db.barns.find_one({"id": "barn"})
            assert (barn["name"], barn["paperwork_renewal_days"]) == ("Renamed Synthetic Barn", 730)
            assert await reviewed_waiver(client, "rider-1") == before
            key = editor_commands.identity(actor, "paperwork_renewal", "save", disabled["request_id"])
            assert await db[editor_commands.COLLECTION].find_one(key) is None

    on_mongo(scenario)


def test_paused_paperwork_draft_discovery_and_original_receipt(on_mongo, renewal_settings_app, monkeypatch):
    import json

    from core import editor_commands, input_recovery

    monkeypatch.setenv("APP_ENV", "test")
    monkeypatch.setenv("COMMS_FEATURES", "paperwork_renewal")
    monkeypatch.setenv("INPUT_RECOVERY_ENABLED", "true")
    monkeypatch.setenv("INPUT_RECOVERY_ACTIVE_KEY_ID", "test-v1")
    monkeypatch.setenv("INPUT_RECOVERY_KEYRING_JSON", json.dumps({"test-v1": input_recovery.b64(bytes(range(32)))}))
    monkeypatch.setenv("INPUT_RECOVERY_RETENTION_POLICY_ID", "test-only-not-production-authority")

    async def scenario(db):
        actor = {"id": "manager", "role": "barn_manager", "barn_id": "barn"}
        await db.barns.insert_one({"id": "barn", "name": "Synthetic Barn", "status": "active", "profile_in_barns": True})
        transport = renewal_settings_app(db, {"manager": actor}, include_recovery=True)
        transport.raise_app_exceptions = True
        async with httpx.AsyncClient(transport=transport, base_url="http://test", headers={"X-Test-Actor": "manager"}) as client:
            draft_context = {"adapter": "paperwork_renewal", "subject_id": "barn", "record_id": None,
                             "source_version": "everyday-editor:v1"}
            opened = await client.post("/api/recovery-drafts/open", json=draft_context)
            assert opened.status_code == 200
            draft = opened.json()
            assert (draft["revision"], draft["snapshot"]) == (0, None)

            command = renewal_command("paused-discovery-renewal-save", await renewal_source(client), 730)
            saved = await client.post(RENEWAL_SAVE, json=command)
            assert saved.status_code == 200 and saved.json()["state"] == "completed", saved.text
            monkeypatch.delenv("COMMS_FEATURES")

            catalogue = await client.get("/api/recovery-drafts/catalogue")
            assert catalogue.status_code == 200 and catalogue.json()["items"] == []
            receipt = await client.get(f'{RENEWAL_SAVE}/{command["request_id"]}')
            assert receipt.status_code == 200 and receipt.json() == saved.json(), receipt.text
            discovery = await client.get("/api/recovery-drafts", params={"adapter": "paperwork_renewal", "subject_id": "barn"})
            assert discovery.status_code == 200
            assert discovery.json() == {"drafts": [{
                "draft_id": draft["draft_id"], "subject_id": "barn", "record_id": None,
                "source_version": "everyday-editor:v1",
            }], "has_more": False, "next_after": None}
            rows = db[editor_commands.COLLECTION]
            assert await rows.count_documents({"actor_id": actor["id"], "barn_id": "barn", "adapter": "paperwork_renewal"}) == 1
            assert await db.barns.find_one({"id": "barn", "paperwork_renewal_days": 730})
            assert await db[input_recovery.COLLECTION].count_documents({"user_id": actor["id"], "barn_id": "barn"}) == 1
            assert await db[input_recovery.COLLECTION].find_one({"draft_id": draft["draft_id"], "revision": 0, "snapshot": None})

    on_mongo(scenario)


def test_other_barns_waiver_stays_due_with_its_own_sources_through_adjustment_and_reset(
    on_mongo, renewal_settings_app, monkeypatch,
):
    monkeypatch.setenv("COMMS_FEATURES", "paperwork_renewal")

    async def scenario(db):
        actors = {barn: {"id": f"{barn}-manager", "role": "barn_manager", "barn_id": barn} for barn in ("barn", "other")}
        await db.barns.insert_many([{"id": barn, "name": barn, "profile_in_barns": True} for barn in actors])
        await db.users.insert_one({"id": "rider-2", "role": "rider", "barn_id": "other", "minor_status": "adult"})
        await db.account_memberships.insert_one({
            "user_id": "rider-2", "barn_id": "other", "role": "rider", "membership_status": "active",
        })
        await seed_renewal_waiver(db, "barn", "rider-1", "t-first", "r-first")
        await seed_renewal_waiver(db, "other", "rider-2", "t-other", "r-other")
        transport = renewal_settings_app(db, actors)
        async with (
            httpx.AsyncClient(transport=transport, base_url="http://test", headers={"X-Test-Actor": "barn"}) as first,
            httpx.AsyncClient(transport=transport, base_url="http://test", headers={"X-Test-Actor": "other"}) as second,
        ):
            unchanged = await reviewed_waiver(second, "rider-2")
            assert unchanged["finding"] == "gap"
            assert [(source["kind"], source["id"]) for source in unchanged["sources"]] == [
                ("document_template", "t-other"), ("document_request", "r-other"),
            ]
            for request_id, days, finding in (("adjust-renewal", 730, "match"), ("reset-renewal", 365, "gap")):
                saved = await first.post(RENEWAL_SAVE, json=renewal_command(request_id, await renewal_source(first), days))
                assert saved.status_code == 200 and saved.json()["state"] == "completed", saved.text
                assert (await reviewed_waiver(first, "rider-1"))["finding"] == finding
                assert await reviewed_waiver(second, "rider-2") == unchanged
                assert "paperwork_renewal_days" not in await db.barns.find_one({"id": "other"})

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
            request("r-v", "t-gone", "emergency_vet_authorization", "completed", **VET_FORM),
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
    asked = []

    async def within_reach(db, user_id, **student):   # core/student_reach.py, whose own tests need a database
        asked.append((user_id, student))
        return False
    monkeypatch.setattr(module.student_reach, "out_of_reach", within_reach)
    response = client.get("/api/paperwork-review/rider-1")
    assert response.status_code == 200 and response.headers["cache-control"] == "no-store, private"
    assert asked == [("m", {"account_id": "rider-1"})]
    # The reader goes too: a staff reader who is a guardian on a request never reads its guardian staff flags (#2117).
    assert calls == [{"barn_id": "barn", "subject_user_id": "rider-1",
                      "reader": {"id": "m", "role": "barn_manager", "barn_id": "barn"}}]

    async def none(db, **kwargs):
        return None
    monkeypatch.setattr(module, "review", none)
    assert client.get("/api/paperwork-review/stranger").status_code == 404


def test_a_signed_amendment_counts_only_from_the_date_it_takes_effect():
    # FF-30-R009: until an amendment takes effect, the agreement it amends stands (lead, #1998 comment 7714441179).
    # The amendment was signed today, so its actual effective date is its proposed one whenever that is later.
    tpl = template("t-release", "media_photo_release", expires_after_days=365)
    signed_long_ago = request("r-1", "t-release", "media_photo_release", "completed",
                              updated_at=(NOW - timedelta(days=400)).isoformat())

    def amendment(starts):
        return request("r-2", "t-release", "media_photo_release", "completed", updated_at=NOW.isoformat(),
                       amends_request_id="r-1", amendment={"number": 2, "effective_from": starts.date().isoformat()})

    args = ([tpl], [signed_long_ago, amendment(NOW + timedelta(days=10))], {"t-release": 1}, "adult")
    waiting = pr.match(*args, NOW)
    assert (waiting["finding"], waiting["reason"]) == ("gap", "completed_request_older_than_template_term")
    in_force = pr.match(*args, NOW + timedelta(days=10))
    assert (in_force["finding"], in_force["reason"]) == ("match", "completed_on_current_version")
    today = pr.match([tpl], [signed_long_ago, amendment(NOW)], {"t-release": 1}, "adult", NOW)
    assert today["finding"] == "match"


def test_an_amendment_waiting_for_its_signed_copy_counts_on_no_day():
    # FF-30-R006: signed, its day reached, and not in effect (core/agreement_amendments.not_in_effect), whatever kind of
    # requirement it is for: the agreement it amends decides, and the review still cites both.
    from core import emergency_vet_form as form
    horse = {"id": "horse-1", "name": "Bay"}
    tpl = template("t-1", form.DOCUMENT_TYPE, expires_after_days=365)
    old = request("r-1", "t-1", form.DOCUMENT_TYPE, "completed", **VET_FORM,
                  updated_at=(NOW - timedelta(days=400)).isoformat())
    change = request("r-2", "t-1", form.DOCUMENT_TYPE, "completed", **VET_FORM, updated_at=NOW.isoformat(),
                     amends_request_id="r-1", amendment={"number": 2, "effective_from": NOW.date().isoformat()})
    args = ([tpl], [old, change], {"t-1": 1}, "adult", NOW)
    assert pr.match(*args)["finding"] == "match"
    waits = pr.match(*args, waiting={"r-2"})
    assert (waits["finding"], waits["reason"]) == ("gap", "completed_request_older_than_template_term")
    assert [s["id"] for s in waits["sources"] if s["kind"] == "document_request"] == ["r-1", "r-2"]
    assert pr.match_by_horse(*args, [horse])["finding"] == "match"
    assert pr.match_by_horse(*args, [horse], waiting={"r-2"})["finding"] == "gap"


def test_an_amendments_date_is_read_as_a_utc_day_even_on_the_barns_clock():
    # Amendment dates are UTC days (core/agreement_lifecycle._today); the boarding agreement's review passes the barn's
    # own clock, which can still read the day before.
    from zoneinfo import ZoneInfo
    utc = datetime(2026, 12, 15, 2, 0, tzinfo=timezone.utc)
    barn_clock = utc.astimezone(ZoneInfo("America/Los_Angeles"))   # 18:00 on December 14
    tpl = template("t-release", "media_photo_release", expires_after_days=365)
    signed_long_ago = request("r-1", "t-release", "media_photo_release", "completed",
                              updated_at=(utc - timedelta(days=400)).isoformat())
    amended = request("r-2", "t-release", "media_photo_release", "completed",
                      updated_at=(utc - timedelta(hours=6)).isoformat(), amends_request_id="r-1",
                      amendment={"number": 2, "effective_from": "2026-12-15"})
    found = pr.match([tpl], [signed_long_ago, amended], {"t-release": 1}, "adult", barn_clock)
    assert (found["finding"], found["reason"]) == ("match", "completed_on_current_version")
