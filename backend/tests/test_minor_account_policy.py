"""Tests for the 6 Sep 2026 founder decisions on minor account policy:

- No account or profile of any kind for a rider under 13.
- A rider under 18 can't self-register -- the account must be created
  through a guardian-authorized workflow that begins with the guardian's
  disclosure/consent, not a direct signup.
- A minor may have their own login credentials once that workflow issues
  them, but a guardian retains full (not partial) access to the account.
- Guardian oversight releases automatically once the minor turns 18.

Covers `core/minor_safety.py` (pure decision logic + the release helper),
`routes/auth.py` (`/auth/signup` age gate for the rider role), and
`routes/student_guardians.py` (create-time under-13 block, forced-full-scope
guardian links, and the new `/issue-login` endpoint).
"""
from __future__ import annotations

from types import SimpleNamespace

import asyncio
import os
from datetime import date
from typing import Any, Dict, List, Optional
from uuid import uuid4

import httpx
from bson import ObjectId

os.environ.setdefault("MONGO_URL", "mongodb://localhost:27017/test")
os.environ.setdefault("DB_NAME", "equinesync_test")

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from core.minor_safety import (
    ACCOUNT_CREATION_ALLOW,
    ACCOUNT_CREATION_BLOCKED_UNDER_13,
    ACCOUNT_CREATION_GUARDIAN_MUST_INITIATE,
    GUARDIAN_LINK_ACTIVE,
    MINOR_STATUS_ADULT,
    MINOR_STATUS_MINOR_13_TO_17,
    MINOR_STATUS_UNDER_13,
    MINOR_STATUS_UNKNOWN,
    account_creation_decision,
    release_adult_guardian_links,
)
from routes.auth import build_router as build_auth_router
from routes.student_guardians import build_router as build_student_guardians_router
from _signup_fixtures import presented_versions, signup_fields  # noqa: E402


# ---------------------------------------------------------------------------
# Pure decision-logic tests -- no fake db needed
# ---------------------------------------------------------------------------

def test_account_creation_decision_under_13_blocked():
    gate = account_creation_decision(MINOR_STATUS_UNDER_13)
    assert gate["decision"] == "block"
    assert gate["reason_code"] == ACCOUNT_CREATION_BLOCKED_UNDER_13


@pytest.mark.parametrize("status", [MINOR_STATUS_MINOR_13_TO_17, MINOR_STATUS_UNKNOWN])
def test_account_creation_decision_minor_requires_guardian(status):
    gate = account_creation_decision(status)
    assert gate["decision"] == "guardian_required"
    assert gate["reason_code"] == ACCOUNT_CREATION_GUARDIAN_MUST_INITIATE


def test_account_creation_decision_adult_allowed():
    gate = account_creation_decision(MINOR_STATUS_ADULT)
    assert gate["decision"] == "allow"
    assert gate["reason_code"] == ACCOUNT_CREATION_ALLOW


# ---------------------------------------------------------------------------
# Shared fake-db harness (repo's established test pattern)
# ---------------------------------------------------------------------------

def _value(doc: Dict[str, Any], key: str) -> Any:
    actual: Any = doc
    for part in key.split("."):
        if not isinstance(actual, dict):
            return None
        actual = actual.get(part)
    return actual


def _matches(doc: Dict[str, Any], query: Dict[str, Any]) -> bool:
    for key, expected in (query or {}).items():
        if key == "$or":
            if not any(_matches(doc, clause) for clause in expected):
                return False
            continue
        actual = _value(doc, key)
        if isinstance(expected, dict) and "$ne" in expected:
            if actual == expected["$ne"]:
                return False
        elif isinstance(expected, dict) and "$in" in expected:
            if actual not in expected["$in"]:
                return False
        elif actual != expected:
            return False
    return True


def _project(doc: Dict[str, Any], projection: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    if not projection:
        return dict(doc)
    included = {k for k, v in projection.items() if v and k != "_id"}
    if not included:
        return {k: v for k, v in doc.items() if k != "_id"}
    return {k: doc.get(k) for k in included if k in doc}


class _Cursor:
    def __init__(self, rows: List[Dict[str, Any]], projection=None):
        self.rows = rows
        self.projection = projection

    def sort(self, *_a, **_kw):
        return self

    async def to_list(self, limit):
        return [_project(row, self.projection) for row in self.rows[:limit]]


class _MongoObjectId:
    """Stands in for bson.ObjectId: not JSON-serialisable by FastAPI."""


class _Collection:
    def __init__(self, rows=None):
        self.rows: List[Dict[str, Any]] = list(rows or [])

    async def find_one(self, query, projection=None):
        for row in self.rows:
            if _matches(row, query):
                return _project(row, projection)
        return None

    def find(self, query=None, projection=None):
        return _Cursor([row for row in self.rows if _matches(row, query or {})], projection)

    async def insert_one(self, doc):
        # Like Motor: the driver sets ``_id`` on the very dict it was handed.
        # Directive 19 finding F-19-1: a handler that returns that dict fails
        # to serialise (HTTP 500 after the row was written).
        doc["_id"] = _MongoObjectId()
        self.rows.append(dict(doc))

    async def update_one(self, query, update):
        for row in self.rows:
            if _matches(row, query):
                row.update(update.get("$set", {}))
                for field, amount in (update.get("$inc") or {}).items():
                    row[field] = (row.get(field) or 0) + amount
                return SimpleNamespace(matched_count=1)
        return SimpleNamespace(matched_count=0)

    async def update_many(self, query, update):
        count = 0
        for row in self.rows:
            if _matches(row, query):
                row.update(update.get("$set", {}))
                count += 1

        class _Result:
            modified_count = count

        return _Result()


class _FakeDB:
    def __init__(self):
        self.users = _Collection([])
        self.student_profiles = _Collection([])
        self.guardian_links = _Collection([])
        self.guardian_workflow_consents = _Collection([])
        self.safeguarding_reports = _Collection([])
        self.account_memberships = _Collection([])
        self.invites = _Collection([])
        self.audit_log = _Collection([])
        self.auth_tokens = _Collection([])
        self.refresh_tokens = _Collection([])
        self.horse_access_grants = _Collection([])  # FD-08: sign-up activates pending leasee grants

    def __getitem__(self, name):
        return getattr(self, name)


def _age_birthdate(age_years: int) -> str:
    today = date.today()
    return date(today.year - age_years, 1, 1).isoformat()


# ---------------------------------------------------------------------------
# release_adult_guardian_links
# ---------------------------------------------------------------------------

def test_release_adult_guardian_links_revokes_once_adult():
    db = _FakeDB()
    db.guardian_links.rows.append({
        "id": "link-1", "student_profile_id": "student-1",
        "guardian_user_id": "guardian-1", "status": GUARDIAN_LINK_ACTIVE,
    })
    student = {"id": "student-1", "birthdate": _age_birthdate(19)}
    revoked = asyncio.run(release_adult_guardian_links(db, student))
    assert revoked == 1
    assert db.guardian_links.rows[0]["status"] == "revoked"
    assert db.guardian_links.rows[0]["revoked_reason"] == "minor_reached_18"


def test_release_adult_guardian_links_noop_for_minor():
    db = _FakeDB()
    db.guardian_links.rows.append({
        "id": "link-1", "student_profile_id": "student-1",
        "guardian_user_id": "guardian-1", "status": GUARDIAN_LINK_ACTIVE,
    })
    student = {"id": "student-1", "birthdate": _age_birthdate(15)}
    revoked = asyncio.run(release_adult_guardian_links(db, student))
    assert revoked == 0
    assert db.guardian_links.rows[0]["status"] == GUARDIAN_LINK_ACTIVE


# ---------------------------------------------------------------------------
# /auth/signup -- rider age gate
# ---------------------------------------------------------------------------

def _auth_client():
    db = _FakeDB()
    app = FastAPI()
    app.include_router(build_auth_router(db), prefix="/api")
    return TestClient(app), db


def test_signup_rider_requires_birthdate():
    client, _ = _auth_client()
    resp = client.post("/api/auth/signup", json={
        **presented_versions(),
        "email": "rider@example.com", "password": "longenough1", "full_name": "R",
        "role": "rider", "accept_terms": True, "accept_privacy": True,
    })
    assert resp.status_code == 422


def test_signup_rider_under_13_blocked():
    client, db = _auth_client()
    resp = client.post("/api/auth/signup", json={
        **presented_versions(),
        "email": "rider@example.com", "password": "longenough1", "full_name": "R",
        "role": "rider", "accept_terms": True, "accept_privacy": True, "birthdate": _age_birthdate(11),
    })
    assert resp.status_code == 403
    assert resp.json()["detail"]["code"] == ACCOUNT_CREATION_BLOCKED_UNDER_13
    assert db.users.rows == []


def test_signup_rider_13_to_17_blocked_from_self_service():
    client, db = _auth_client()
    resp = client.post("/api/auth/signup", json={
        **presented_versions(),
        "email": "rider@example.com", "password": "longenough1", "full_name": "R",
        "role": "rider", "accept_terms": True, "accept_privacy": True, "birthdate": _age_birthdate(15),
    })
    assert resp.status_code == 403
    assert resp.json()["detail"]["code"] == ACCOUNT_CREATION_GUARDIAN_MUST_INITIATE
    assert db.users.rows == []


def test_signup_rider_adult_allowed():
    client, db = _auth_client()
    resp = client.post("/api/auth/signup", json={
        **presented_versions(),
        "email": "rider@example.com", "password": "longenough1", "full_name": "R",
        "role": "rider", "accept_terms": True, "accept_privacy": True, "birthdate": _age_birthdate(30),
    })
    assert resp.status_code == 200, resp.text
    assert len(db.users.rows) == 1
    assert db.users.rows[0]["minor_status"] == MINOR_STATUS_ADULT


def test_signup_owner_role_unaffected_by_birthdate_requirement():
    client, db = _auth_client()
    resp = client.post("/api/auth/signup", json={
        "email": "owner@example.com", "password": "longenough1", "full_name": "O",
        "role": "horse_owner", **signup_fields("horse_owner"),
    })
    assert resp.status_code == 200, resp.text


# ---------------------------------------------------------------------------
# student_guardians.py -- create-time block, forced full scope, issue-login
# ---------------------------------------------------------------------------

def _sg_client(db: _FakeDB, user: Dict[str, Any]):
    async def get_current_user():
        return dict(user)

    async def mailer_send(*_a, **_kw):
        return None

    def base_url_from_request(_request):
        return "https://example.test"

    def new_id():
        return f"new-{len(db.student_profiles.rows) + len(db.guardian_links.rows) + len(db.users.rows) + 1}"

    app = FastAPI()
    app.include_router(
        build_student_guardians_router(
            db=db,
            get_current_user=get_current_user,
            mailer_send=mailer_send,
            base_url_from_request=base_url_from_request,
            new_id=new_id,
        ),
        prefix="/api",
    )
    return TestClient(app)


def _staff(**overrides) -> Dict[str, Any]:
    base = {"id": "staff-1", "role": "admin", "barn_id": "primary", "email": "staff@example.com"}
    base.update(overrides)
    return base


def test_create_student_profile_blocks_under_13():
    db = _FakeDB()
    client = _sg_client(db, _staff())
    resp = client.post("/api/student-profiles", json={
        "display_name": "Junior Rider", "birthdate": _age_birthdate(10),
    })
    assert resp.status_code == 422
    assert db.student_profiles.rows == []


def test_create_student_profile_allows_13_to_17():
    db = _FakeDB()
    client = _sg_client(db, _staff())
    resp = client.post("/api/student-profiles", json={
        "display_name": "Teen Rider", "birthdate": _age_birthdate(15),
    })
    assert resp.status_code == 200, resp.text
    assert len(db.student_profiles.rows) == 1


def _atomic_guardian_app(db):
    """Real Mongo transactions; the actor remains this module's router fixture."""
    async def get_current_user():
        return _staff()

    async def mailer_send(*_args, **_kwargs):
        raise AssertionError("These policy checks must not deliver external mail")

    app = FastAPI()
    app.include_router(build_student_guardians_router(
        db=db, get_current_user=get_current_user, mailer_send=mailer_send,
        base_url_from_request=lambda _request: "https://example.test",
        new_id=lambda: uuid4().hex), prefix="/api")
    return app


async def _atomic_guardian_seed(db, *, status):
    # Canonical writer authority is backed by actual fixture rows, not a
    # pretend transaction or a bypass of actor/facility admission.
    await db.barns.insert_one({"id": "primary", "status": "active"})
    await db.users.insert_many([
        {**_staff(), "account_status": "active"},
        {"id": "guardian-1", "barn_id": "primary", "role": "parent", "account_status": "active"},
    ])
    await db.student_profiles.insert_one({
        "id": "student-1", "barn_id": "primary", "display_name": "Teen Rider",
        "birthdate": _age_birthdate(15), "minor_status": MINOR_STATUS_MINOR_13_TO_17,
        "status": status,
    })


def test_guardian_link_forces_full_scope_even_if_narrower_requested():
    from test_care_editor_recovery import run_db

    async def check(db):
        await _atomic_guardian_seed(db, status="draft")
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=_atomic_guardian_app(db)), base_url="http://test") as client:
            resp = await client.post("/api/student-profiles/student-1/guardian-links", json={
                "guardian_user_id": "guardian-1",
                "authority_scopes": ["COMMUNICATION"],  # narrowing must still be ignored
            })
        assert resp.status_code == 200, resp.text
        link = await db.guardian_links.find_one({})
        assert await db.guardian_links.count_documents({}) == 1
        assert isinstance(link["_id"], ObjectId)
        assert "_id" not in resp.json() and resp.json()["id"] == link["id"]
        assert "COMMUNICATION" in link["authority_scopes"]
        assert "ACCOUNT_CREATION" in link["authority_scopes"]
        assert "BILLING_PAYMENT" in link["authority_scopes"]
        assert len(link["authority_scopes"]) == len(
            __import__("core.minor_safety", fromlist=["GUARDIAN_AUTHORITY_SCOPES"]).GUARDIAN_AUTHORITY_SCOPES
        )
        assert (await db.student_profiles.find_one({"id": "student-1"}))["guardian_safeguarding_version"] == 1

    run_db(check)


def test_issue_login_blocked_without_guardian_consent():
    db = _FakeDB()
    db.student_profiles.rows.append({
        "id": "student-1", "barn_id": "primary", "display_name": "Teen Rider",
        "birthdate": _age_birthdate(15), "minor_status": MINOR_STATUS_MINOR_13_TO_17,
        "status": "guardian_pending",
    })
    client = _sg_client(db, _staff())
    resp = client.post("/api/student-profiles/student-1/issue-login", json={
        "email": "teen@example.com", "password": "longenough1",
        "scope_reference": "student_profile:student-1:account_creation",
    })
    assert resp.status_code == 403
    assert db.users.rows == []


def _child_agreement_fixture(db):
    db.student_profiles.rows.append({
        "id": "student-1", "barn_id": "primary", "display_name": "Teen Rider",
        "birthdate": _age_birthdate(15), "minor_status": MINOR_STATUS_MINOR_13_TO_17,
        "status": "guardian_pending",
    })
    db.users.rows.append({"id": "guardian-1", "barn_id": "primary", "role": "parent"})
    db.guardian_links.rows.append({
        "id": "link-1", "barn_id": "primary", "student_profile_id": "student-1",
        "guardian_user_id": "guardian-1", "status": GUARDIAN_LINK_ACTIVE,
        "authority_scopes": ["ACCOUNT_CREATION"],
    })
    scope_ref = "student_profile:student-1:account_creation"
    db.guardian_workflow_consents.rows.append({
        "id": "consent-1", "barn_id": "primary", "student_profile_id": "student-1",
        "guardian_user_id": "guardian-1", "workflow": "account_creation",
        "scope_reference": scope_ref, "policy_version": "v1", "status": "granted",
    })

    return scope_ref


def test_staff_workflow_grant_alone_cannot_sign_legal_texts_for_a_child():
    db = _FakeDB()
    scope = _child_agreement_fixture(db)
    client = _sg_client(db, _staff())
    response = client.post("/api/student-profiles/student-1/issue-login", json={
        **presented_versions(),
        "email": "teen@example.com", "password": "longenough1", "scope_reference": scope,
        "accept_terms": True, "accept_privacy": True,
    })
    assert response.status_code == 403
    assert not any(u.get("email") == "teen@example.com" for u in db.users.rows)


@pytest.fixture
def approved_child_login(client, isolated_app_database, monkeypatch):
    from unittest.mock import AsyncMock
    from _signup_fixtures import accepted_documents
    from test_guardian_account_agreements import setup_student
    from test_invite_barn_binding import _seed_admin
    from routes import auth

    db = isolated_app_database
    _, guardian, profile = setup_student(db, with_account=False)
    _, admin = _seed_admin(db, "primary")
    db.student_profiles.update_one({"id": profile["id"]}, {"$set": {"status": "guardian_pending"}})
    signed = client.post("/api/student-profiles/student/account-agreements/consent",
                         headers=guardian, json=accepted_documents())
    assert signed.status_code == 200, signed.text
    send_mail = AsyncMock(return_value={"status": "sent"})
    monkeypatch.setattr(auth, "send_email", send_mail)

    def issue():
        return client.post("/api/student-profiles/student/issue-login", headers=admin, json={
            "email": "teen@example.com", "password": "longenough1", "scope_reference": "login",
        })

    return issue, send_mail


def test_issue_login_succeeds_with_granted_consent(approved_child_login, isolated_app_database):
    db = isolated_app_database
    issue, _ = approved_child_login
    expected = db.guardian_workflow_consents.find_one({"id": "consent"})["signup_consent"]
    response = issue()
    assert response.status_code == 200, response.text
    assert db.users.count_documents({"email": "teen@example.com"}) == 1
    rider = db.users.find_one({"id": response.json()["user_id"]})
    assert rider["email"] == "teen@example.com" and rider["role"] == "rider"
    assert rider["signup_consent"] == expected
    profile = db.student_profiles.find_one({"id": "student"})
    assert profile["linked_user_id"] == rider["id"] and profile["status"] == "lesson_ready"


def test_issue_login_rejects_already_linked_student():
    db = _FakeDB()
    db.student_profiles.rows.append({
        "id": "student-1", "barn_id": "primary", "display_name": "Teen Rider",
        "birthdate": _age_birthdate(15), "minor_status": MINOR_STATUS_MINOR_13_TO_17,
        "status": "lesson_ready", "linked_user_id": "existing-user",
    })
    client = _sg_client(db, _staff())
    resp = client.post("/api/student-profiles/student-1/issue-login", json={
        "email": "teen2@example.com", "password": "longenough1",
        "scope_reference": "student_profile:student-1:account_creation",
    })
    assert resp.status_code == 409


def test_guardian_consent_response_is_the_row_without_the_mongo_id():
    """F-19-1: committed real ObjectId must not escape in the response DTO."""
    from test_care_editor_recovery import run_db

    async def check(db):
        await _atomic_guardian_seed(db, status="guardian_pending")
        await db.guardian_links.insert_one({
            "id": "link-1", "barn_id": "primary", "student_profile_id": "student-1",
            "guardian_user_id": "guardian-1", "status": GUARDIAN_LINK_ACTIVE,
            "authority_scopes": ["ACCOUNT_CREATION"],
        })
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=_atomic_guardian_app(db)), base_url="http://test") as client:
            resp = await client.post("/api/student-profiles/student-1/guardian-consents", json={
                "guardian_user_id": "guardian-1", "workflow": "account_creation",
                "scope_reference": "student_profile:student-1:account_creation", "policy_version": "v1",
            })
        assert resp.status_code == 200, resp.text
        body = resp.json()
        stored = await db.guardian_workflow_consents.find_one({})
        assert await db.guardian_workflow_consents.count_documents({}) == 1
        assert isinstance(stored["_id"], ObjectId)
        assert "_id" not in body and body["status"] == "granted" and body["id"] == stored["id"]
        assert body == {key: value for key, value in stored.items() if key != "_id"}
        assert (await db.student_profiles.find_one({"id": "student-1"}))["guardian_safeguarding_version"] == 1

    run_db(check)


def test_issue_login_sends_the_address_verification_so_the_minor_can_sign_in(approved_child_login, isolated_app_database):
    """The issued login has a usable email verification even when verification is mandatory to sign in."""
    issue, send_mail = approved_child_login
    response = issue()
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["verification_email_sent"] is True
    token = body["dev_verification_token"]
    assert token and "password" not in str(body).lower()
    send_mail.assert_awaited_once()
    message = send_mail.await_args.kwargs
    assert message["to"] == "teen@example.com" and message["template"] == "verify_email"
    assert message["variables"]["verify_url"].endswith(f"?token={token}")
    tokens = list(isolated_app_database.auth_tokens.find({"user_id": body["user_id"]}))
    assert len(tokens) == 1 and tokens[0]["purpose"] == "email_verify"


def test_a_changed_guardian_revision_stops_child_login_creation(approved_child_login, isolated_app_database, monkeypatch):
    from routes import student_guardians as guardians

    db = isolated_app_database
    issue, _ = approved_child_login
    original = guardians._signed_guardian_agreement
    changed = False

    async def authority_changed(*args, **kwargs):
        nonlocal changed
        receipt = await original(*args, **kwargs)
        if not changed:
            changed = True
            db.student_profiles.update_one({"id": "student"}, {"$inc": {"guardian_safeguarding_version": 1}})
        return receipt

    monkeypatch.setattr(guardians, "_signed_guardian_agreement", authority_changed)
    assert issue().status_code == 409
    assert changed
    assert db.users.find_one({"email": "teen@example.com"}) is None
    assert not db.student_profiles.find_one({"id": "student"}).get("linked_user_id")


def test_agreement_must_match_the_named_guardian_and_both_current_versions():
    from core import signup_requirements
    from routes.student_guardians import _current_guardian_receipt
    receipt = signup_requirements.consent_record({**presented_versions(), "accept_terms": True, "accept_privacy": True},
        now_iso="2026-11-21T12:00:00Z", ip=None, source="guardian_account_creation")
    signed = {**receipt, "accepted_by_user_id": "parent-1"}
    def current(record):
        return _current_guardian_receipt({"guardian_user_id": "parent-1", "signup_consent": record})
    assert current(signed) == signed
    assert current({**signed, "accepted_by_user_id": "different-person"}) is None
    assert current({**signed, "terms_version": "old"}) is None
    assert current({**signed, "privacy_version": "old"}) is None
    assert current({**signed, "source": "registration"}) is None
    assert current("old record") is None


def test_guardian_invitation_receipt_requires_the_same_invitation_rider_and_current_signer():
    from routes.student_guardians import _signed_invitation
    from core.signup_requirements import TERMS_VERSION, PRIVACY_VERSION
    receipt = {"source": "guardian_invitation", "invite_id": "west", "accepted_by_user_id": "parent",
               "terms_version": TERMS_VERSION, "privacy_version": PRIVACY_VERSION}
    subject = {"student_id": "rider", "user_id": "account"}
    invite = {"id": "west", "guardian_legal_request": {**subject, "receipt": receipt}}
    assert _signed_invitation(invite, subject, ["parent"]) == receipt
    assert _signed_invitation({**invite, "id": "east"}, subject, ["parent"]) is None
    assert _signed_invitation(invite, {**subject, "student_id": "sibling"}, ["parent"]) is None
    assert _signed_invitation(invite, {**subject, "user_id": "other"}, ["parent"]) is None
    assert _signed_invitation(invite, subject, ["replacement"]) is None
