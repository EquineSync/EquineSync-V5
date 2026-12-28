"""FF-02-R003 (a): a service provider's sign-up licence text becomes one pending claim, behind
PROVIDER_FEATURES=credentials, for new sign-ups only (the lead's answer on #1672, 8135037928).

Each of the lead's conditions has a test here:
1. The sign-up claim passes the claim route's own checks (core/provider_credentials.check_new_claim) and limits, and
   a later claim with the same licence key makes no second pending row. Anything refused is left out and the sign-up
   still succeeds.
2. The log line names the reason code and the account id, never the typed text.
3. The reviewer records the licensing authority when deciding; a claim that names none can't be verified without it.
4. Retention: a sign-up claim is a licence check like any other, so an account's deletion keeps it cut to
   KEPT_AFTER_DELETION, as every claim is.
5. No backfill: an account made before the switch was on keeps its text and gets no claim.
"""
from __future__ import annotations

import logging
import sys
import uuid
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
for path in (ROOT / "backend", Path(__file__).resolve().parent):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

from core import privileged_session  # noqa: E402
from core import provider_credentials as pc  # noqa: E402
from core.auth import create_token  # noqa: E402
from _signup_fixtures import signup_fields  # noqa: E402

TEXT = "KY-Vet 00417"
LOGGER = "core.provider_credentials"


@pytest.fixture
def enabled(monkeypatch):
    monkeypatch.setenv("PROVIDER_FEATURES", "credentials")


@pytest.fixture
def reviewer(isolated_app_database, monkeypatch):
    monkeypatch.setattr(privileged_session, "enforce", lambda user: {"ok": True})
    monkeypatch.setattr(privileged_session, "touch_activity", lambda user, db=None: None)
    monkeypatch.setattr(privileged_session, "enforce_step_up", lambda user, now=None: {"ok": True})
    uid = f"reviewer-{uuid.uuid4().hex[:8]}"
    isolated_app_database.users.insert_one({"id": uid, "role": "admin", "platform_role": "platform_admin",
                                            "email": uid + "@example.invalid", "full_name": "Reviewer",
                                            "account_status": "active", "role_status": "active"})
    return {"Authorization": "Bearer " + create_token(uid, "admin", None)}


def _sign_up(client, provider_type="veterinarian", text=TEXT, state="ky"):
    email = f"provider_{uuid.uuid4().hex[:10]}@example.com"
    fields = signup_fields("service_provider", provider_type=provider_type, credential_license=text)
    fields["state"] = state
    made = client.post("/api/auth/signup", json={"email": email, "password": "securepass1", "full_name": "Pat Provider",
                                                 "role": "service_provider", **fields})
    assert made.status_code == 200, made.text
    return made.json()


def _claims(db, uid):
    return list(db[pc.COLLECTION].find({"provider_user_id": uid}, {"_id": 0}))


def _headers(made):
    return {"Authorization": f"Bearer {made['token']}"} if made.get("token") else None


# ---------------------------------------------------------------------------
# The claim a sign-up makes

def test_a_providers_sign_up_text_becomes_one_pending_claim(client, isolated_app_database, enabled):
    made = _sign_up(client)
    uid = made["user"]["id"]
    [row] = _claims(isolated_app_database, uid)
    assert (row["status"], row["source"], row["self_reported"]) == (pc.PENDING_REVIEW, pc.SOURCE_SIGNUP, True)
    assert (row["kind"], row["credential_label"]) == (pc.KIND_VETERINARY_LICENSE, "Veterinary licence")
    assert (row["jurisdiction"], row["license_number"], row["license_key"]) == ("KY", TEXT, pc.license_key(TEXT))
    assert row["issuer"] is None and row["claimed_expires_at"] is None
    assert [h["event"] for h in row["history"]] == ["claimed"]
    audit = isolated_app_database.audit_log.find_one({"action": "provider_credential.claimed", "resource_id": row["id"]})
    assert audit["metadata"] == {"kind": pc.KIND_VETERINARY_LICENSE, "jurisdiction": "KY", "source": pc.SOURCE_SIGNUP}
    # The text stays on the profile, as before.
    assert isolated_app_database.users.find_one({"id": uid})["profile"]["credential_license"] == TEXT


@pytest.mark.parametrize("provider_type,kind", [
    ("veterinarian", pc.KIND_VETERINARY_LICENSE), ("farrier", pc.KIND_FARRIER_CERTIFICATION),
    ("dentist", pc.KIND_PROFESSIONAL_LICENSE), ("bodyworker", pc.KIND_CERTIFICATION),
    ("hauler", pc.KIND_CERTIFICATION), ("other", pc.KIND_CERTIFICATION)])
def test_the_kind_follows_the_provider_type(client, isolated_app_database, enabled, provider_type, kind):
    made = _sign_up(client, provider_type=provider_type)
    [row] = _claims(isolated_app_database, made["user"]["id"])
    assert (row["kind"], row["credential_label"]) == (kind, pc.KIND_NAMES[kind])


def test_with_the_switch_off_a_sign_up_makes_no_claim(client, isolated_app_database, monkeypatch):
    monkeypatch.delenv("PROVIDER_FEATURES", raising=False)
    made = _sign_up(client)
    assert _claims(isolated_app_database, made["user"]["id"]) == []


def test_a_sign_up_with_no_text_makes_no_claim_and_logs_nothing(client, isolated_app_database, enabled, caplog):
    caplog.set_level(logging.INFO, logger=LOGGER)
    made = _sign_up(client, provider_type="bodyworker", text="")
    assert _claims(isolated_app_database, made["user"]["id"]) == []
    assert "signup_claim_skipped" not in caplog.text


# ---------------------------------------------------------------------------
# 1 and 2: the claim route's checks, and a log line that names no value

@pytest.mark.parametrize("text,state,reason", [
    ("-- / --", "ky", "no_letters_or_digits"),     # the claim route: "must contain letters or digits"
    ("A" * (pc.NUMBER_MAX + 1), "ky", "number_too_long"),   # the claim route's length limit
    (TEXT, "k", "jurisdiction"),                    # the claim route's jurisdiction limit
])
def test_text_the_claim_route_refuses_makes_no_claim_and_the_sign_up_succeeds(client, isolated_app_database, enabled,
                                                                              caplog, text, state, reason):
    caplog.set_level(logging.INFO, logger=LOGGER)
    made = _sign_up(client, text=text, state=state)
    uid = made["user"]["id"]
    assert _claims(isolated_app_database, uid) == []
    lines = [r.getMessage() for r in caplog.records if "signup_claim_skipped" in r.getMessage()]
    assert lines == [f"provider_credential.signup_claim_skipped reason={reason} user_id={uid}"]
    assert text not in caplog.text


def test_a_later_claim_of_the_same_licence_key_makes_no_second_pending_row(client, isolated_app_database, enabled):
    made = _sign_up(client)
    uid = made["user"]["id"]
    again = client.post("/api/service-provider/credentials", headers=_headers(made), json={
        "kind": "veterinary_license", "credential_label": "My licence", "issuer": "Synthetic State Board",
        "jurisdiction": "ky", "license_number": "ky vet-00417"})   # the same key in another spelling
    assert again.status_code == 409 and again.json()["detail"] == "You already have this credential on record.", \
        again.text
    assert [r["status"] for r in _claims(isolated_app_database, uid)] == [pc.PENDING_REVIEW]


def test_the_claim_route_answers_as_before_through_the_shared_checks(client, isolated_app_database, enabled):
    made = _sign_up(client)
    body = {"kind": "veterinary_license", "credential_label": "Second", "issuer": "Synthetic State Board",
            "jurisdiction": "TN", "license_number": "TN-1"}
    first = client.post("/api/service-provider/credentials", headers=_headers(made), json=body)
    assert first.status_code == 200 and first.json().get("source") is None, first.text
    assert first.json()["issuer"] == "Synthetic State Board"


def test_a_claim_that_cant_be_stored_never_fails_the_sign_up_and_its_log_names_no_value(
        client, isolated_app_database, enabled, monkeypatch, caplog):
    caplog.set_level(logging.INFO, logger=LOGGER)

    async def down(*args, **kwargs):
        raise RuntimeError(f"synthetic store failure for {TEXT}")
    monkeypatch.setattr(pc, "check_new_claim", down)
    made = _sign_up(client)
    uid = made["user"]["id"]
    assert _claims(isolated_app_database, uid) == []
    lines = [r.getMessage() for r in caplog.records if "signup_claim_skipped" in r.getMessage()]
    assert lines == [f"provider_credential.signup_claim_skipped reason=error:RuntimeError user_id={uid}"]
    assert TEXT not in caplog.text


# ---------------------------------------------------------------------------
# 3. The reviewer records the licensing authority when deciding

VERIFY = {"source": "https://board.example.invalid/lookup (synthetic)", "identity_match": True,
          "authority_status_seen": "Active", "no_expiry_confirmed": True}


def _decide(client, headers, row, action, **extra):
    return client.post(f"/api/admin/provider-credentials/{row['id']}/decision", headers=headers,
                       json={"action": action, "expected_revision": row["revision"], **extra})


def test_a_sign_up_claim_cant_be_verified_without_a_licensing_authority(client, isolated_app_database, enabled,
                                                                       reviewer):
    made = _sign_up(client)
    [row] = _claims(isolated_app_database, made["user"]["id"])
    refused = _decide(client, reviewer, row, "verify", **VERIFY)
    assert (refused.status_code, refused.json()["detail"]) == (
        422, "Record the licensing authority: this credential doesn't name one."), refused.text
    assert _claims(isolated_app_database, made["user"]["id"]) == [row]


def test_the_reviewer_records_the_licensing_authority_when_verifying(client, isolated_app_database, enabled, reviewer):
    made = _sign_up(client)
    [row] = _claims(isolated_app_database, made["user"]["id"])
    r = _decide(client, reviewer, row, "verify", issuer="Kentucky Board of Veterinary Examiners", **VERIFY)
    assert r.status_code == 200, r.text
    [after] = _claims(isolated_app_database, made["user"]["id"])
    assert (after["status"], after["issuer"]) == (pc.VERIFIED, "Kentucky Board of Veterinary Examiners")
    audit = isolated_app_database.audit_log.find_one({"action": "provider_credential.verify",
                                                      "resource_id": row["id"]})
    assert audit["metadata"]["issuer_recorded"] is True


def test_the_reviewer_can_record_it_on_a_decline_too(client, isolated_app_database, enabled, reviewer):
    made = _sign_up(client)
    [row] = _claims(isolated_app_database, made["user"]["id"])
    r = _decide(client, reviewer, row, "reject", issuer="Kentucky Board of Veterinary Examiners",
                reason="No such licence on the board's register.")
    assert r.status_code == 200, r.text
    [after] = _claims(isolated_app_database, made["user"]["id"])
    assert (after["status"], after["issuer"]) == (pc.REJECTED, "Kentucky Board of Veterinary Examiners")


def test_an_issuer_the_provider_named_is_not_replaced(client, isolated_app_database, enabled, reviewer):
    made = _sign_up(client)
    body = {"kind": "veterinary_license", "credential_label": "Second", "issuer": "Synthetic State Board",
            "jurisdiction": "TN", "license_number": "TN-1"}
    row = client.post("/api/service-provider/credentials", headers=_headers(made), json=body).json()
    refused = _decide(client, reviewer, row, "verify", issuer="Another board", **VERIFY)
    assert (refused.status_code, refused.json()["detail"]) == (
        422, "This credential already names its licensing authority."), refused.text
    assert isolated_app_database[pc.COLLECTION].find_one({"id": row["id"]})["issuer"] == "Synthetic State Board"
    # One the provider named is verified as before, with no issuer sent.
    assert _decide(client, reviewer, row, "verify", **VERIFY).status_code == 200


# ---------------------------------------------------------------------------
# 4. Retention, and 5. no backfill

def test_an_accounts_deletion_keeps_its_sign_up_claim_cut_as_every_claim_is(client, isolated_app_database, enabled):
    from core.db import db as app_db   # the app's own handle on the database isolated_app_database cleans
    made = _sign_up(client)
    uid = made["user"]["id"]

    async def close():
        return await pc.close_for_deleted_account(app_db, uid, at="2026-12-28T00:00:00+00:00")
    assert client.portal.call(close) == 1
    [kept] = _claims(isolated_app_database, uid)
    assert set(kept) <= pc.KEPT_AFTER_DELETION and kept[pc.RETENTION_FROM]
    assert (kept["license_number"], kept["issuer"]) == (TEXT, None)
    assert "source" not in kept and "credential_label" not in kept


def test_an_account_made_before_the_switch_keeps_its_text_and_gets_no_claim(client, isolated_app_database,
                                                                           monkeypatch):
    monkeypatch.delenv("PROVIDER_FEATURES", raising=False)
    made = _sign_up(client)
    monkeypatch.setenv("PROVIDER_FEATURES", "credentials")
    uid = made["user"]["id"]
    listed = client.get("/api/service-provider/credentials", headers=_headers(made))
    assert listed.status_code == 200 and listed.json()["items"] == [], listed.text
    assert _claims(isolated_app_database, uid) == []
    assert isolated_app_database.users.find_one({"id": uid})["profile"]["credential_license"] == TEXT
