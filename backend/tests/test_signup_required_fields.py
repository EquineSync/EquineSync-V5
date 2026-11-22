"""FD-2026-09-09-06 — required sign-up fields per public enrollment path.

The founder's decision (docs/FOUNDER_DECISIONS_2026-09-09.md) fixes what
each of the four public paths collects at sign-up. These tests pin that the
public ``/auth/signup`` route refuses a thinner account for horse owners,
trainers, barn owners, and service providers, accepts the decided shape,
stores the decided fields, and records the two legal agreements on all paths.

Fake DB (the repo's in-process auth harness), no Mongo, no network.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

os.environ.setdefault("MONGO_URL", "mongodb://localhost:27017/test")
os.environ.setdefault("DB_NAME", "equinesync_test")

ROOT = Path(__file__).resolve().parents[2]
BACKEND = ROOT / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))
if str(BACKEND / "tests") not in sys.path:
    sys.path.insert(0, str(BACKEND / "tests"))

from _signup_fixtures import presented_versions, signup_fields  # noqa: E402
from test_minor_account_policy import _Collection, _FakeDB, _age_birthdate  # noqa: E402

from core import signup_requirements as rules  # noqa: E402
from routes.auth import build_router as build_auth_router  # noqa: E402

BASE = {"email": "who@example.com", "password": "longenough1", "full_name": "Who Ever"}


class _DB(_FakeDB):
    """The auth harness's fake DB, plus any collection the sign-up route
    touches on the way (barn owners get onboarding progress, for one)."""

    def __getattr__(self, name):
        coll = _Collection([])
        setattr(self, name, coll)
        return coll


@pytest.fixture(autouse=True)
def _quiet_audit(monkeypatch):
    """The audit trail writes through the real Motor client; stub it so a
    Mongo-less run does not pay a server-selection timeout per request."""
    captured = []

    async def record(**kwargs):
        captured.append(kwargs)

    monkeypatch.setattr("core.audit.record", record)
    return captured


def _client():
    db = _DB()
    app = FastAPI()
    app.include_router(build_auth_router(db), prefix="/api")
    return TestClient(app), db


def _post(client, role, **over):
    body = {**BASE, "role": role, **signup_fields(role)}
    profile = dict(body["profile"])
    profile.update(over.pop("profile", {}))
    body["profile"] = profile
    body.update(over)
    return client.post("/api/auth/signup", json=body)


def _detail(resp):
    return resp.json()["detail"]


# ---------------------------------------------------------------------------
# The rule, as data
# ---------------------------------------------------------------------------

def test_the_four_decided_paths_and_their_fields_match_the_decision():
    assert rules.DECIDED_PATH_ROLES == ("horse_owner", "trainer", "barn_owner", "service_provider")
    assert rules.COMMON_REQUIRED == ("phone", "country", "state")
    assert [f for f, _l, _a in rules.PROFILE_REQUIRED["horse_owner"]] == ["horse_name", "horse_relationship"]
    assert [f for f, _l, _a in rules.PROFILE_REQUIRED["trainer"]] == [
        "display_name", "facility_affiliation", "service_area", "role_type"]
    assert [f for f, _l, _a in rules.PROFILE_REQUIRED["barn_owner"]] == [
        "facility_name", "facility_address", "facility_role"]
    assert [f for f, _l, _a in rules.PROFILE_REQUIRED["service_provider"]] == [
        "provider_type", "billing_identity", "service_area"]
    assert rules.PROFILE_OPTIONAL["horse_owner"] == ("facility_association",)
    assert rules.LICENSED_PROVIDER_TYPES == ("veterinarian", "farrier")
    doc = (ROOT / "docs" / "FOUNDER_DECISIONS_2026-09-09.md").read_text(encoding="utf-8")
    assert "FD-2026-09-09-06" in doc and "credential/license field when applicable" in doc


@pytest.mark.parametrize("role", rules.DECIDED_PATH_ROLES)
def test_each_decided_path_accepts_the_decided_shape_and_stores_it(role):
    client, db = _client()
    r = _post(client, role)
    assert r.status_code == 200, r.text
    row = db.users.rows[0]
    assert row["phone"] == "555-0100" and row["country"] == "US" and row["state"] == "KY"
    consent = row["signup_consent"]
    assert consent["terms_version"] == rules.TERMS_VERSION and consent["privacy_version"] == rules.PRIVACY_VERSION
    assert consent["terms_accepted_at"] and consent["source"] == "marketplace_signup"
    for field, _label, _allowed in rules.PROFILE_REQUIRED[role]:
        assert row["profile"][field]
    # Founder, 12 Nov 2026 (supersedes FD-07): no public sign-up role is held for review.
    assert r.json()["user"]["role_status"] == "active" and row["role_status"] == "active"
    assert row["workspace"] == "private" and row["barn_id"]  # its own workspace (FD-2026-10-02-44)


@pytest.mark.parametrize("role", rules.DECIDED_PATH_ROLES)
def test_a_thin_body_is_refused_with_every_missing_field_named(role):
    """The pre-FD-06 minimal body (email, password, name, role) no longer
    creates an account on a decided path."""
    client, db = _client()
    r = client.post("/api/auth/signup", json={**BASE, "role": role})
    assert r.status_code == 422, r.text
    d = _detail(r)
    assert d["code"] == "signup_fields_required" and d["role"] == role
    expected = ["phone", "country", "state", "accept_terms", "accept_privacy"] + [
        f for f, _l, _a in rules.PROFILE_REQUIRED[role]]
    assert d["missing"] == expected
    assert d["invalid"] == {}
    assert "Required sign-up fields are missing" in d["message"]
    assert db.users.rows == []


def test_consent_must_be_explicit_true_for_both_terms_and_privacy():
    client, db = _client()
    assert _detail(_post(client, "horse_owner", accept_terms=False))["missing"] == ["accept_terms"]
    assert _detail(_post(client, "horse_owner", accept_privacy=None))["missing"] == ["accept_privacy"]
    assert _detail(_post(client, "horse_owner", accept_terms=False, accept_privacy=False))["missing"] == [
        "accept_terms", "accept_privacy"]
    assert db.users.rows == []
    assert _post(client, "horse_owner").status_code == 200


def test_blank_strings_do_not_count_as_present():
    client, _ = _client()
    d = _detail(_post(client, "trainer", phone="   ", profile={"service_area": ""}))
    assert d["missing"] == ["phone", "service_area"]


def test_closed_vocabularies_are_enforced_and_case_normalised():
    client, db = _client()
    d = _detail(_post(client, "horse_owner", profile={"horse_relationship": "friend"}))
    assert d["missing"] == [] and "horse_relationship" in d["invalid"]
    assert "owner, co_owner, lessee, authorized_agent, rider, guardian, staff" in d["invalid"]["horse_relationship"]
    assert _post(client, "horse_owner", profile={"horse_relationship": "Lessee"}).status_code == 200
    assert db.users.rows[-1]["profile"]["horse_relationship"] == "lessee"
    for role, field, bad in (("trainer", "role_type", "coach"), ("barn_owner", "facility_role", "tenant"),
                             ("service_provider", "provider_type", "psychic"),
                             ("service_provider", "billing_identity", "trust")):
        d = _detail(_post(client, role, email=f"{role}-{field}@example.com", profile={field: bad}))
        assert field in d["invalid"], (role, field)


def test_credential_or_license_is_required_for_veterinarians_and_farriers_only():
    client, db = _client()
    for ptype in ("veterinarian", "farrier"):
        d = _detail(_post(client, "service_provider", email=f"{ptype}@example.com",
                          profile={"provider_type": ptype, "credential_license": ""}))
        assert d["missing"] == ["credential_license"], ptype
    ok = _post(client, "service_provider", email="body@example.com",
               profile={"provider_type": "bodyworker", "credential_license": ""})
    assert ok.status_code == 200, ok.text
    assert "credential_license" not in db.users.rows[-1]["profile"]
    vet = _post(client, "service_provider", email="vet@example.com",
                profile={"provider_type": "veterinarian", "credential_license": "KY-VET-1234"})
    assert vet.status_code == 200 and db.users.rows[-1]["profile"]["credential_license"] == "KY-VET-1234"


def test_legacy_profile_keys_are_accepted_as_aliases():
    client, db = _client()
    r = _post(client, "barn_owner", profile={"facility_name": "", "barn_name": "Old Key Stables"})
    assert r.status_code == 200, r.text
    assert db.users.rows[-1]["profile"]["facility_name"] == "Old Key Stables"
    r = _post(client, "service_provider", email="sp@example.com",
              profile={"provider_type": "", "service_type": "hauler"})
    assert r.status_code == 200 and db.users.rows[-1]["profile"]["provider_type"] == "hauler"


def test_limited_individual_owner_trial_is_the_horse_owner_path():
    """The invite-less rider/guardian/staff fallback creates a horse_owner
    account; the facility, trainer, or provider it names is the association."""
    client, db = _client()
    r = _post(client, "horse_owner", enrollment_path="limited_individual_owner_trial",
              profile={"horse_relationship": "guardian", "facility_or_provider_name": "Willow Barn",
                       "facility_or_provider_contact": "barn@example.com"})
    assert r.status_code == 200, r.text
    row = db.users.rows[-1]
    assert row["enrollment_path"] == "limited_individual_owner_trial"
    assert row["profile"]["facility_association"] == "Willow Barn"
    assert row["profile"]["horse_relationship"] == "guardian"


def test_legacy_adult_rider_requires_both_agreements_and_records_current_versions():
    """An adult rider using the old role-only payload still accepts both texts."""
    client, db = _client()
    thin = {**BASE, "role": "rider", "birthdate": _age_birthdate(30)}
    for choices in ({}, {"accept_terms": True}, {"accept_privacy": True}):
        response = client.post("/api/auth/signup", json={**thin, **choices})
        assert response.status_code == 422
        assert not db.users.rows

    response = client.post("/api/auth/signup", json={**presented_versions(), **thin, "accept_terms": True, "accept_privacy": True})
    assert response.status_code == 200, response.text
    record = db.users.rows[-1]["signup_consent"]
    assert record["terms_version"] == rules.TERMS_VERSION
    assert record["privacy_version"] == rules.PRIVACY_VERSION
    assert record["terms_accepted_at"] == record["privacy_accepted_at"]


def test_registration_checks_both_agreements_before_creating_the_account():
    client, db = _client()
    for choice in ({}, {"accept_terms": True}, {"accept_privacy": True}, {**presented_versions(), "accept_terms": "yes", "accept_privacy": True}):
        result = client.post("/api/auth/register", json={**BASE, **choice})
        assert result.status_code == 422
        assert not db.users.rows
    result = client.post("/api/auth/register", json={**presented_versions(), **BASE, "accept_terms": True, "accept_privacy": True})
    assert result.status_code == 200, result.text
    record = db.users.rows[-1]["signup_consent"]
    assert record["source"] == "registration"
    assert record["terms_version"] == rules.TERMS_VERSION
    assert record["privacy_version"] == rules.PRIVACY_VERSION



@pytest.mark.parametrize(("choices", "missing"), [
    ({**presented_versions(), "accept_terms": False, "accept_privacy": True}, ["accept_terms"]),
    ({"accept_terms": True, "accept_privacy": False}, ["accept_privacy"]),
    ({**presented_versions(), "accept_terms": True, "accept_privacy": True}, []),
])
def test_documents_need_independent_affirmative_choices(choices, missing):
    assert rules.missing_agreements(choices) == missing
    record = rules.consent_record(choices, now_iso="2026-11-21T12:00:00Z", ip=None)
    assert (record is None) == bool(missing)



def test_rejection_is_audited_and_writes_nothing(_quiet_audit):
    captured = _quiet_audit
    client, db = _client()
    assert client.post("/api/auth/signup", json={**BASE, "role": "trainer"}).status_code == 422
    assert db.users.rows == []
    rejected = [c for c in captured if c["action"] == "auth.signup_rejected"]
    assert len(rejected) == 1 and rejected[0]["outcome"] == "denied"
    assert rejected[0]["metadata"]["role"] == "trainer" and "phone" in rejected[0]["metadata"]["missing"]
    assert "password" not in str(rejected[0]["metadata"])


def test_signup_page_collects_the_same_fields_before_creating_the_account():
    src = (ROOT / "frontend" / "src" / "pages" / "Signup.jsx").read_text(encoding="utf-8")
    assert 'REQUIRED_PATH_ROLES = new Set(["horse_owner", "trainer", "barn_owner", "service_provider"])' in src
    for key in ("horse_relationship", "display_name", "facility_affiliation", "role_type", "facility_name",
                "facility_address", "facility_role", "provider_type", "billing_identity", "credential_license"):
        assert f'name: "{key}"' in src, key
    assert 'data-testid="signup-country"' in src and 'data-testid="signup-state"' in src
    assert 'AccountAgreements prefix="signup" values={form} onChange={updateForm}' in src
    assert "...presentedAgreements(form)" in src
    agreements = (ROOT / "frontend/src/components/AccountAgreements.jsx").read_text(encoding="utf-8")
    assert "accept_terms: values.accept_terms" in agreements and "accept_privacy: values.accept_privacy" in agreements
    assert "terms_version: LEGAL_DOCS.terms.version" in agreements and "privacy_version: LEGAL_DOCS.privacy.version" in agreements
    # The account is created after the profile and consent step, not before it.
    assert src.index("await submitAccount()") > src.index("stepIdx === 1")
    assert "signup_fields_required" in src
    # The RF5-pinned limited-trial surfaces are untouched.
    for pin in ("facility_or_provider_contact", "signup-step-limited-trial", "signup-finish-limited-trial",
                "Continue with limited access", "signup-change-role-path", "signup-enrollment-context"):
        assert pin in src, pin


# ---------------------------------------------------------------------------
# Founder, 12 Nov 2026: no sign-up role is held for review
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("role", ["trainer", "barn_owner", "service_provider"])
def test_a_new_signup_is_not_held_and_the_guard_still_blocks_rejected_and_old_held_accounts(role):
    """The decision supersedes FD-2026-09-09-07. A new sign-up in a role that
    used to be held is active and passes the pending-account guard. The guard
    itself stays: it still refuses an account an admin rejected, and an account
    held before the decision, outside the paths that finish signing up."""
    from core.auth import pending_account_blocked
    from routes.auth import MARKETPLACE_PENDING_REVIEW_ROLES

    assert not MARKETPLACE_PENDING_REVIEW_ROLES
    client, db = _client()
    assert _post(client, role).status_code == 200
    row = db.users.rows[0]
    assert row["role_status"] == "active" and row["signup_source"] == "marketplace"
    assert pending_account_blocked(row, "/api/horses") is False
    for held in ("rejected", "pending_review"):
        assert pending_account_blocked({**row, "role_status": held}, "/api/horses") is True
        assert pending_account_blocked({**row, "role_status": held}, "/api/account/export") is False


@pytest.mark.parametrize("held", ["rejected", "pending_review"])
@pytest.mark.parametrize("role", ["trainer", "barn_owner", "service_provider"])
def test_a_rejected_or_still_held_account_is_refused_on_real_routes(monkeypatch, role, held):
    """The guard, through a request. The account signs up on the real route and
    is active; an admin then rejects it (or it is one held before 12 Nov 2026).
    Its own token is refused on real routes by the real ``get_current_user``,
    with the guard's words, and nothing is written. The same token, active
    again, is let through, so the refusal is the guard's and nothing else's."""
    from core import auth as core_auth
    from routes.barn_joining import build_router as build_barn_joining_router
    from routes.membership import build_router as build_membership_router

    client, db = _client()
    monkeypatch.setattr(core_auth, "db", db)
    monkeypatch.setenv("ENFORCE_EMAIL_VERIFICATION", "false")
    for build in (build_barn_joining_router, build_membership_router):
        client.app.include_router(build(db=db, get_current_user=core_auth.get_current_user), prefix="/api")

    signed = _post(client, role)
    assert signed.status_code == 200, signed.text
    headers = {"Authorization": f"Bearer {signed.json()['token']}"}
    row = db.users.rows[0]
    assert row["role_status"] == "active"
    before = dict(row)

    calls = (
        ("GET", "/api/barn-access", None),
        ("POST", "/api/barn-access/create", {"name": "Held Barn", "facility_type": "boarding"}),
        ("POST", "/api/barn-access/requests", {"barn_id": "barn-1"}),
        ("POST", "/api/membership/start-trial", {"tier": "service_provider_premium", "origin_url": "https://x.test"}),
    )
    row["role_status"] = held
    for method, path, body in calls:
        r = client.request(method, path, json=body, headers=headers)
        assert r.status_code == 403 and r.json()["detail"] == core_auth.PENDING_REFUSAL, (path, r.status_code, r.text)
    assert row == {**before, "role_status": held}            # no trial started, no barn, no workspace change
    assert not db.barns.rows and not db.barn_join_requests.rows

    row["role_status"] = "active"
    r = client.get("/api/barn-access", headers=headers)
    assert r.status_code == 200, r.text


@pytest.mark.parametrize("path", ["register", "signup"])
@pytest.mark.parametrize("displayed", [{}, {"terms_version": "previous", "privacy_version": rules.PRIVACY_VERSION},
                                       {"terms_version": rules.TERMS_VERSION, "privacy_version": "previous"}])
def test_no_account_is_created_for_unspecified_or_outdated_editions(path, displayed):
    client, db = _client()
    body = {**BASE, **signup_fields("horse_owner"), "role": "horse_owner", **displayed}
    if not displayed:
        del body["terms_version"], body["privacy_version"]
    response = client.post("/api/auth/" + path, json=body)
    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "legal_versions_changed"
    assert not db.users.rows
