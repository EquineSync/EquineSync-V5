"""DocuSign Connect signs each message once per HMAC key on the account
(X-DocuSign-Signature-1, -2, ...). The key this service holds may be any of
them, so the webhook accepts a match in any signature header, and a refusal
logs why (reason and header numbers) without any value (FF-30-R010)."""
from __future__ import annotations

import json
import logging

from fastapi import FastAPI
from fastapi.testclient import TestClient

from core.document_signing import docusign_hmac_failure, docusign_hmac_signature, verify_docusign_hmac
from routes.document_signatures import build_router

ENV = {"DOCUSIGN_WEBHOOKS_ENABLED": "true", "DOCUSIGN_WEBHOOK_SECRET": "our-key",
       "DOCUSIGN_CONNECT_CONFIGURATION_ID": "22209160", "DOCUSIGN_ACCOUNT_ID": "api-account-guid"}
BODY = json.dumps({"event": "envelope-completed", "configurationId": "22209160",
                   "data": {"accountId": "api-account-guid", "envelopeId": "env-1"}}, separators=(",", ":")).encode()
OURS = docusign_hmac_signature(BODY, "our-key")
OTHER = docusign_hmac_signature(BODY, "another-key-on-the-account")


def test_our_key_may_sign_any_header_number():
    assert verify_docusign_hmac(BODY, {"X-DocuSign-Signature-1": OURS}, ENV) is True
    assert verify_docusign_hmac(BODY, {"X-DocuSign-Signature-1": OTHER, "X-DocuSign-Signature-2": OURS}, ENV) is True
    assert verify_docusign_hmac(BODY, {"x-docusign-signature-3": OURS, "X-DocuSign-Signature-1": OTHER}, ENV) is True


def test_no_matching_header_is_refused():
    assert verify_docusign_hmac(BODY, {"X-DocuSign-Signature-1": OTHER, "X-DocuSign-Signature-2": OTHER}, ENV) is False
    assert verify_docusign_hmac(BODY + b" ", {"X-DocuSign-Signature-2": OURS}, ENV) is False
    assert verify_docusign_hmac(BODY, {}, ENV) is False
    # Only numbered signature headers count.
    assert verify_docusign_hmac(BODY, {"X-DocuSign-Signature-x": OURS, "X-DocuSign-Signature": OURS}, ENV) is False
    assert verify_docusign_hmac(BODY, {"X-DocuSign-Signature-1": ""}, ENV) is False


def test_odd_headers_are_refused_not_errors():
    # A superscript digit passes str.isdigit() but not int(); a non-ASCII value breaks a str compare_digest.
    assert verify_docusign_hmac(BODY, {"X-DocuSign-Signature-\u00b2": OURS}, ENV) is False
    assert verify_docusign_hmac(BODY, {"X-DocuSign-Signature-1": "sig\u00e9"}, ENV) is False
    assert verify_docusign_hmac(BODY, {"X-DocuSign-Signature-1": "sig\u00e9", "X-DocuSign-Signature-2": OURS}, ENV) is True


def test_failure_says_why_without_values():
    assert docusign_hmac_failure(BODY, {"X-DocuSign-Signature-2": OURS}, ENV) is None
    assert docusign_hmac_failure(BODY, {"X-DocuSign-Signature-1": OURS}, {**ENV, "DOCUSIGN_WEBHOOK_SECRET": " "}) == {
        "reason": "secret_not_set", "signature_headers": [1]}
    assert docusign_hmac_failure(BODY, {"Content-Type": "application/json"}, ENV) == {
        "reason": "no_signature_header", "signature_headers": []}
    failure = docusign_hmac_failure(BODY, {"X-DocuSign-Signature-2": OTHER, "X-DocuSign-Signature-1": OTHER}, ENV)
    assert failure == {"reason": "no_signature_matched", "signature_headers": [1, 2]}
    assert OTHER not in repr(failure) and OURS not in repr(failure) and "our-key" not in repr(failure)


def _client(monkeypatch):
    for key, value in ENV.items():
        monkeypatch.setenv(key, value)
    app = FastAPI()
    app.include_router(build_router(get_current_user=lambda: {}, db=object()), prefix="/api")
    return TestClient(app)


def test_route_refusal_logs_the_reason_and_header_numbers_only(monkeypatch, caplog):
    client = _client(monkeypatch)
    with caplog.at_level(logging.WARNING, logger="routes.document_signatures"):
        response = client.post("/api/document-signatures/docusign/webhook", content=BODY,
                               headers={"Content-Type": "application/json", "X-DocuSign-Signature-1": OTHER})
    assert response.status_code == 401
    logged = [r.getMessage() for r in caplog.records if r.name == "routes.document_signatures"]
    assert logged and "no_signature_matched" in logged[0] and "[1]" in logged[0]
    assert OTHER not in " ".join(logged) and OURS not in " ".join(logged) and "our-key" not in " ".join(logged)
