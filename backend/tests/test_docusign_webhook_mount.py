"""The DocuSign Connect webhook through the real application (FF-30-R010).

DocuSign never signs in. The document-signatures router is mounted behind the
signed-in facility gate, which answered every Connect call with 401 before the
route ran (staging, 31 Oct: the founder's two signed sandbox envelopes never
completed). The webhook now has its own router, mounted like the Stripe
webhooks; the rest of the router keeps the gate.
"""
from __future__ import annotations

import json

from core.document_signing import docusign_hmac_signature

ENV = {"DOCUSIGN_WEBHOOKS_ENABLED": "true", "DOCUSIGN_WEBHOOK_SECRET": "mount-test-key",
       "DOCUSIGN_CONNECT_CONFIGURATION_ID": "22209160", "DOCUSIGN_ACCOUNT_ID": "api-account-guid"}
BODY = json.dumps({"event": "envelope-completed", "configurationId": "22209160",
                   "data": {"accountId": "api-account-guid", "envelopeId": "env-not-on-file",
                            "envelopeSummary": {"status": "completed"}}}, separators=(",", ":")).encode()
WEBHOOK = "/api/document-signatures/docusign/webhook"


def _env(monkeypatch):
    for key, value in ENV.items():
        monkeypatch.setenv(key, value)


def test_an_anonymous_connect_call_reaches_the_webhook(app_client, monkeypatch):
    _env(monkeypatch)
    signed = app_client.post(WEBHOOK, content=BODY, headers={"Content-Type": "application/json",
                                                             "X-DocuSign-Signature-1": docusign_hmac_signature(BODY, "mount-test-key")})
    assert signed.status_code == 200, signed.text
    assert signed.json()["accepted"] is True and signed.json()["matched"] is False


def test_the_webhook_still_refuses_a_bad_signature_itself(app_client, monkeypatch):
    _env(monkeypatch)
    forged = app_client.post(WEBHOOK, content=BODY, headers={"Content-Type": "application/json",
                                                             "X-DocuSign-Signature-1": docusign_hmac_signature(BODY, "not-our-key")})
    assert forged.status_code == 401
    assert forged.json()["detail"] == "Invalid DocuSign webhook signature"


def test_the_rest_of_the_router_still_needs_a_sign_in(app_client):
    assert app_client.get("/api/document-signatures/providers").status_code == 401
    assert app_client.get("/api/document-signatures/requests").status_code == 401
    assert app_client.post("/api/document-signatures/requests", json={}).status_code == 401
