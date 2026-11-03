"""FF-07-R002 slice A2: a completed DocuSign lease agreement starts the lease it was made for (founder, 31 Oct 2026).

- ``lease_agreement`` is a DocuSign document type (founder row D1), required of no one by role or workflow.
- A signature request can name a lease (``leasee_grant_id``) only if it is a lease agreement, for a lease in this
  barn that awaits its agreement, signed by that lease's own lessee.
- The Connect webhook, when such a request completes, starts the lease once: repeated events change nothing, a
  lease revoked meanwhile is never started, and requests for other documents never touch a lease.

Real Mongo for the webhook path; the HMAC and Connect checks are the production ones.
"""
from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI, HTTPException

ROOT = Path(__file__).resolve().parents[2]
BACKEND = ROOT / "backend"
for p in (BACKEND, BACKEND / "tests"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

import test_leasee_grants as fd08t  # noqa: E402
from core import audit, docusign_envelopes, document_workflows, hlc_features  # noqa: E402
from core import lease_agreements, leasee_grants as lg  # noqa: E402
from core.document_signing import docusign_hmac_signature  # noqa: E402
from routes.document_signatures import build_router  # noqa: E402
from test_onboarding_recovery_commands import run_db  # noqa: E402

OWNER, LESSEE, MANAGER = fd08t.OWNER, fd08t.LESSEE, fd08t.MANAGER
WEBHOOK_ENV = {"DOCUSIGN_WEBHOOKS_ENABLED": "true", "DOCUSIGN_WEBHOOK_SECRET": "webhook-secret",
               "DOCUSIGN_CONNECT_CONFIGURATION_ID": "22209160", "DOCUSIGN_ACCOUNT_ID": "api-account-guid"}


@pytest.fixture(autouse=True)
def _quiet(monkeypatch):
    async def noop(**kwargs):
        return None
    monkeypatch.setattr(audit, "record", noop)
    for key, value in WEBHOOK_ENV.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setenv(hlc_features.ENV_VAR, hlc_features.LEASE_AGREEMENT_ACTIVATION)


def _payload(envelope_id, status):
    return {"event": f"envelope-{status}", "configurationId": "22209160", "generatedDateTime": "2026-11-03T10:00:00Z",
            "data": {"accountId": "api-account-guid", "envelopeId": envelope_id,
                     "envelopeSummary": {"status": status, "statusChangedDateTime": "2026-11-03T10:00:00Z"}}}


async def _post(db, payload):
    app = FastAPI()
    app.include_router(build_router(get_current_user=lambda: {}, db=db), prefix="/api")
    body = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    headers = {"X-DocuSign-Signature-1": docusign_hmac_signature(body, "webhook-secret"),
               "Content-Type": "application/json"}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        return await client.post("/api/document-signatures/docusign/webhook", content=body, headers=headers)


async def _seed(db, *, document_type="lease_agreement", envelope="env-lease-1"):
    await db.horses.insert_one(dict(fd08t.BELLA))
    grant = lg.new_grant(horse=fd08t.BELLA, grantor=OWNER, grantor_kind="owner", grantee_user_id="lessee-1",
                         grantee_email="lee@x.test", ends_at=None, note=None, now=lg.now_utc(), awaiting_agreement=True)
    await db[lg.COLLECTION].insert_one(dict(grant))
    request = {"id": "doc_req_lease", "barn_id": "barn-1", "document_type": document_type, "subject_user_id": "lessee-1",
               "provider": document_workflows.PROVIDER_DOCUSIGN, "workflow_kind": document_workflows.WORKFLOW_PROVIDER_SIGNATURE,
               "provider_envelope_id": envelope, "status": "sent", "local_status": "sent",
               "leasee_grant_id": grant["id"], "horse_id": "h-bella"}
    await db.document_requests.insert_one(dict(request))
    return grant["id"]


def test_the_lease_agreement_is_a_docusign_type_required_of_no_one():
    contract = document_workflows.DOCUMENT_TYPE_MATRIX["lease_agreement"]
    assert "lease_agreement" in document_workflows.LEGAL_DOCUMENT_TYPES and "lease_agreement" in docusign_envelopes.SEND_TYPES
    assert contract["provider"] == document_workflows.PROVIDER_DOCUSIGN
    assert contract["required_for_roles"] == contract["required_for_workflows"] == contract["required_for_customer_types"] == []


def test_a_request_names_only_an_awaiting_lease_signed_by_its_own_lessee():
    db = fd08t._db()
    gid = fd08t._grant(db, OWNER, user_id="lessee-1").json()["grant"]["id"]

    def link(grant_id=gid, subject="lessee-1", document_type="lease_agreement", user=MANAGER):
        return asyncio.run(lease_agreements.grant_for_signature_request(db, dict(user), grant_id, subject, document_type))

    assert link()["id"] == gid
    for kwargs, code in (({"document_type": "general_liability_waiver"}, 422), ({"subject": "owner-1"}, 422),
                         ({"grant_id": "nope"}, 404), ({"user": fd08t.FAR_OWNER}, 404)):
        with pytest.raises(HTTPException) as err:
            link(**kwargs)
        assert err.value.status_code == code
    fd08t._client(db, OWNER).post(f"/api/horses/h-bella/leasee-grants/{gid}/revoke", json={"reason": "off"})
    with pytest.raises(HTTPException) as err:
        link()
    assert err.value.status_code == 409


@pytest.mark.requires_mongo
def test_a_completed_lease_envelope_starts_its_lease_once(_require_mongo):
    async def check(db):
        gid = await _seed(db)
        assert (await _post(db, _payload("env-lease-1", "sent"))).status_code == 200
        assert (await db[lg.COLLECTION].find_one({"id": gid}))["status"] == "pending"     # sent is not signed
        done = await _post(db, _payload("env-lease-1", "completed"))
        assert done.status_code == 200, done.text
        row = await db[lg.COLLECTION].find_one({"id": gid}, {"_id": 0})
        assert (row["status"], row["awaiting_agreement"]) == ("active", False)
        assert row["agreement"]["kind"] == "docusign" and row["agreement"]["request_id"] == "doc_req_lease"
        assert "lessee-1" in (await db.horses.find_one({"id": "h-bella"}))[lg.HORSE_FIELD]
        activated_at = row["activated_at"]
        assert (await _post(db, _payload("env-lease-1", "completed"))).status_code == 200
        assert (await db[lg.COLLECTION].find_one({"id": gid}))["activated_at"] == activated_at
    run_db(check)


@pytest.mark.requires_mongo
def test_a_revoked_lease_or_another_document_is_never_started(_require_mongo):
    async def check(db):
        gid = await _seed(db)
        await db[lg.COLLECTION].update_one({"id": gid}, {"$set": {"status": "revoked"}})
        assert (await _post(db, _payload("env-lease-1", "completed"))).status_code == 200
        assert (await db[lg.COLLECTION].find_one({"id": gid}))["status"] == "revoked"
        assert "lessee-1" not in ((await db.horses.find_one({"id": "h-bella"})).get(lg.HORSE_FIELD) or [])
    run_db(check)

    async def other(db):
        gid = await _seed(db, document_type="general_liability_waiver", envelope="env-waiver")
        assert (await _post(db, _payload("env-waiver", "completed"))).status_code == 200
        assert (await db[lg.COLLECTION].find_one({"id": gid}))["status"] == "pending"
    run_db(other)


async def _api(db, user, body):
    app = FastAPI()
    app.include_router(build_router(get_current_user=lambda: dict(user), db=db), prefix="/api")
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        return await client.post("/api/document-signatures/requests", json=body)


@pytest.mark.requires_mongo
def test_the_request_route_links_only_a_lease_agreement_and_records_the_lease(_require_mongo):
    async def check(db):
        gid = await _seed(db)
        await db.document_templates.insert_many([
            {"id": "tmpl-lease", "barn_id": "barn-1", "document_type": "lease_agreement", "display_name": "Lease",
             "workflow_kind": document_workflows.WORKFLOW_PROVIDER_SIGNATURE, "provider": document_workflows.PROVIDER_DOCUSIGN},
            {"id": "tmpl-waiver", "barn_id": "barn-1", "document_type": "general_liability_waiver", "display_name": "Waiver",
             "workflow_kind": document_workflows.WORKFLOW_PROVIDER_SIGNATURE, "provider": document_workflows.PROVIDER_DOCUSIGN}])
        body = {"template_id": "tmpl-lease", "subject_user_id": "lessee-1", "minor_status": "adult", "leasee_grant_id": gid}
        made = await _api(db, MANAGER, body)
        assert made.status_code == 200, made.text
        stored = await db.document_requests.find_one({"id": made.json().get("id") or made.json()["request"]["id"]})
        assert (stored["leasee_grant_id"], stored["horse_id"]) == (gid, "h-bella")
        assert (await _api(db, MANAGER, {**body, "template_id": "tmpl-waiver"})).status_code == 422
        assert (await _api(db, MANAGER, {**body, "subject_user_id": "owner-1"})).status_code == 422
        await db.student_profiles.insert_one({"id": "sp-other", "barn_id": "barn-1", "user_id": "someone-else"})
        assert (await _api(db, MANAGER, {**body, "subject_student_profile_id": "sp-other"})).status_code == 422
    run_db(check)


@pytest.mark.requires_mongo
def test_a_guardian_signed_copy_starts_the_minors_lease(_require_mongo):
    from core import guardian_envelopes
    async def check(db):
        gid = await _seed(db, envelope=None)
        # The lessee is a minor: their verified guardian signs (founder row D3), as on every DocuSign agreement.
        await db.student_profiles.insert_one({"id": "sp-lee", "barn_id": "barn-1", "user_id": "lessee-1",
                                              "minor_status": "minor_13_to_17"})
        await db.guardian_links.insert_one({"id": "gl-1", "barn_id": "barn-1", "student_profile_id": "sp-lee",
                                            "guardian_user_id": "guardian-1", "status": "active", "version": 1,
                                            "authority_scopes": ["DOCUMENT_SIGNATURE"]})
        await db.guardian_workflow_consents.insert_one({
            "id": "c-1", "barn_id": "barn-1", "student_profile_id": "sp-lee", "guardian_user_id": "guardian-1",
            "workflow": "document_signature", "scope_reference": "document_template:tpl-lease:v1",
            "policy_version": "lease_agreement-v1", "status": "granted", "version": 1})
        await db.document_requests.update_one({"id": "doc_req_lease"}, {"$set": {
            "subject_student_profile_id": "sp-lee", "minor_status": "minor_13_to_17",
            "guardian_guard_workflow": "document_signature",
            "guardian_guard_scope_reference": "document_template:tpl-lease:v1",
            "guardian_guard_policy_version": "lease_agreement-v1"}})
        parent = await db.document_requests.find_one({"id": "doc_req_lease"}, {"_id": 0})
        child = guardian_envelopes.child_row(parent, "guardian-1", ["guardian-1"])
        child.update(provider_envelope_id="env-guardian", status="sent", local_status="sent")
        await db.document_requests.insert_one(dict(child))
        done = await _post(db, _payload("env-guardian", "completed"))
        assert done.status_code == 200, done.text
        assert (await db.document_requests.find_one({"id": "doc_req_lease"}))["local_status"] == "completed"
        row = await db[lg.COLLECTION].find_one({"id": gid}, {"_id": 0})
        assert row["status"] == "active" and row["agreement"]["request_id"] == "doc_req_lease"
    run_db(check)


@pytest.mark.requires_mongo
def test_the_gated_webhook_path_starts_the_lease_too(_require_mongo, monkeypatch):
    from core import comms_features
    monkeypatch.setenv(comms_features.ENV_VAR, comms_features.SIGNATURE_WEBHOOK_GATE)
    async def check(db):
        gid = await _seed(db)
        done = await _post(db, _payload("env-lease-1", "completed"))
        assert done.status_code == 200, done.text
        assert (await db[lg.COLLECTION].find_one({"id": gid}))["status"] == "active"
    run_db(check)


@pytest.mark.requires_mongo
def test_a_retry_heals_an_interrupted_start_and_a_lease_that_cannot_start_is_audited(_require_mongo, monkeypatch):
    seen = []

    async def record(**kwargs):
        seen.append(kwargs)
    monkeypatch.setattr(audit, "record", record)

    async def check(db):
        gid = await _seed(db)
        # The start wrote the lease but stopped before putting the lessee on the horse.
        await db[lg.COLLECTION].update_one({"id": gid}, {"$set": {
            "status": "active", "awaiting_agreement": False,
            "agreement": {"kind": "docusign", "request_id": "doc_req_lease"}}})
        assert (await _post(db, _payload("env-lease-1", "completed"))).status_code == 200
        assert "lessee-1" in (await db.horses.find_one({"id": "h-bella"}))[lg.HORSE_FIELD]
    run_db(check)

    async def ended(db):
        gid = await _seed(db)
        await db[lg.COLLECTION].update_one({"id": gid}, {"$set": {"ends_at": "2020-01-01T00:00:00+00:00"}})
        assert (await _post(db, _payload("env-lease-1", "completed"))).status_code == 200
        assert (await db[lg.COLLECTION].find_one({"id": gid}))["status"] == "pending"
        assert (await _post(db, _payload("env-lease-1", "completed"))).status_code == 200   # a repeated event
        assert len([a for a in seen if a["action"] == "leasee_grant.agreement_not_started" and a["resource_id"] == gid]) == 1
    run_db(ended)
