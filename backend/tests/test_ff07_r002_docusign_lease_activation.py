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
