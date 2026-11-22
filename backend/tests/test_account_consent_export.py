"""Whose acceptance details the self-service account download exposes."""

import pytest

from core.account_lifecycle import _account_export_row
from core.auth import create_token
from core.signup_requirements import PRIVACY_VERSION, TERMS_VERSION, consent_record


def _receipt(source):
    choices = {"accept_terms": True, "terms_version": TERMS_VERSION,
               "accept_privacy": True, "privacy_version": PRIVACY_VERSION}
    return consent_record(choices, now_iso="2026-11-01T10:15:00Z",
                          ip="192.0.2.12", source=source)


def _download(client, database, receipt, role):
    user_id, barn_id = "export-account", "export-barn"
    database.users.insert_one({"id": user_id, "barn_id": barn_id, "role": role,
                               "email": "account@example.com", "signup_consent": receipt})
    response = client.get("/api/account/export", headers={
        "Authorization": f"Bearer {create_token(user_id, role, barn_id)}"})
    assert response.status_code == 200
    return response.json()["account"]["signup_consent"]


@pytest.mark.parametrize("source", ["guardian_account_creation", "guardian_invitation"])
def test_guardian_receipt_exports_only_editions_times_and_relationship(client, isolated_app_database, source):
    receipt = {**_receipt(source), "accepted_by_user_id": "export-guardian"}
    if source == "guardian_invitation":
        receipt["invite_id"] = "export-invitation"

    exported = _download(client, isolated_app_database, receipt, "rider")

    assert exported == {"terms_version": TERMS_VERSION, "privacy_version": PRIVACY_VERSION,
                        "terms_accepted_at": receipt["terms_accepted_at"],
                        "privacy_accepted_at": receipt["privacy_accepted_at"], "accepted_by": "your guardian"}


def test_own_receipt_keeps_the_signup_source_and_ip(client, isolated_app_database):
    receipt = _receipt("marketplace_signup")

    assert _download(client, isolated_app_database, receipt, "horse_owner") == receipt


@pytest.mark.parametrize(("source", "signer"), [("guardian_invitation", None), ("legacy_signup", "export-guardian")])
def test_either_guardian_source_or_another_signer_protects_an_incomplete_receipt(source, signer):
    receipt = _receipt(source)
    if signer is not None:
        receipt["accepted_by_user_id"] = signer

    exported = _account_export_row({"id": "export-account", "signup_consent": receipt})["signup_consent"]

    assert set(exported) == {"terms_version", "privacy_version", "terms_accepted_at", "privacy_accepted_at", "accepted_by"}
    assert exported["accepted_by"] == "your guardian"
