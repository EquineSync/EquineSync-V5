"""Tests for routes/account.py + core/account_lifecycle.py.

Covers the PIA-identified gap closure (FD-OPS-038): self-service export and
deletion, the minor-safeguarding self-delete block, guardian-assisted
deletion clearing that same block, and the two continuity protections (sole
active guardian, sole barn admin) that stay hard blocks regardless of who
initiates the request.
"""
from __future__ import annotations

import asyncio
from copy import deepcopy
import os
from typing import Any, Dict, List, Optional

import pytest

os.environ.setdefault("MONGO_URL", "mongodb://localhost:27017/test")
os.environ.setdefault("DB_NAME", "equinesync_test")

from fastapi import FastAPI
from fastapi.testclient import TestClient

from core import audit
from core.account_lifecycle import export_user_data
from routes.account import build_router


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
        if isinstance(expected, dict) and "$in" in expected:
            if actual not in expected["$in"]:
                return False
        elif isinstance(expected, dict) and "$nin" in expected:
            if actual in expected["$nin"]:
                return False
        elif isinstance(expected, dict) and "$ne" in expected:
            if actual == expected["$ne"]:
                return False
        elif isinstance(actual, list) and not isinstance(expected, (dict, list)):
            if expected not in actual:   # as MongoDB matches a value inside an array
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

    def sort(self, *args, **kwargs):
        return self

    async def to_list(self, limit):
        return [_project(row, self.projection) for row in self.rows[:limit]]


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

    async def count_documents(self, query=None):
        return len([row for row in self.rows if _matches(row, query or {})])

    async def insert_one(self, doc):
        self.rows.append(dict(doc))

    async def update_one(self, query, update):
        for row in self.rows:
            if _matches(row, query):
                row.update(update.get("$set", {}))
                return
        raise AssertionError(f"update_one matched nothing: {query}")

    async def delete_many(self, query):
        before = len(self.rows)
        self.rows = [row for row in self.rows if not _matches(row, query)]
        return before - len(self.rows)

    async def update_many(self, query, update):
        count = 0
        for row in self.rows:
            if _matches(row, query):
                row.update(update.get("$set", {}))
                count += 1
        return count


class _FakeDB:
    def __init__(self):
        self.users = _Collection([])
        self.student_profiles = _Collection([])
        self.riders = _Collection([])
        self.guardian_links = _Collection([])
        self.horse_health_review_grants = _Collection([])
        self.trainer_horse_grants = _Collection([])
        self.trainer_client_links = _Collection([])
        self.horse_health_review_delegations = _Collection([])
        self.guardian_workflow_consents = _Collection([])
        self.owners = _Collection([])
        self.invoices = _Collection([])
        self.messages = _Collection([])
        self.incidents = _Collection([])
        self.horses = _Collection([])
        self.horse_provider_assignments = _Collection([])
        self.audit_log = _Collection([])
        self.refresh_tokens = _Collection([])
        self.subscriptions = _Collection([])
        self.barns = _Collection([])   # the personal workspace's Stripe customer (routes/account.py reads it)
        self.barn = _Collection([])    # the older barn record: a deletion blanks the person's address in both
        self.store_billing_events = _Collection([])
        self.account_memberships = _Collection([])
        self.owner_tack_items = _Collection([])
        self.recurring_orders = _Collection([])
        self.report_settings = _Collection([])   # FF-37-R002: exported and deleted with the account
        self.assistant_daily_counts = _Collection([])   # FD-2026-12-18-01 step 1c: a person's own, the same
        self.assistant_answer_reports = _Collection([])   # step 1d: the answers a person reported, the same
        self.emergency_care_clause_approvals = _Collection([])   # #1597: a person's clause approvals are exported
        self.provider_credentials = _Collection([])   # board #1708: a provider's licence checks are exported
        self.safeguarding_reports = _Collection([])   # C48: the export hides a case's rows from its parties
        self.service_opening_interests = _Collection([])   # a deletion clears the person from these
        self.provider_service_requests = _Collection([])   # and from the requests they made
        self.provider_visit_requests = _Collection([])
        self.barn_join_requests = _Collection([])
        self.provider_booking_requests = _Collection([])
        self.service_requests = _Collection([])
        self.care_owner_requests = _Collection([])
        self.clinical_correction_requests = _Collection([])
        self.horse_identity_requests = _Collection([])
        self.horse_document_requests = _Collection([])
        self.turnout_change_requests = _Collection([])
        self.legal_holds = _Collection([])   # 21f: every deletion reads the active holds first
        self.guardian_terms_agreements = _Collection([])   # #1587 PR 4: an export reads the agreements given for a child

    def __getitem__(self, name):
        return getattr(self, name)


@pytest.fixture(autouse=True)
def fake_db(monkeypatch):
    """Keep the real audit writer on in-memory storage, including route tests."""
    db = _FakeDB()
    monkeypatch.setattr(audit, "db", db)
    return db


def _client(db: _FakeDB, user: Dict[str, Any]):
    async def get_current_user():
        return dict(user)

    app = FastAPI()
    app.include_router(build_router(db=db, get_current_user=get_current_user), prefix="/api")
    return TestClient(app)


def _adult(**overrides) -> Dict[str, Any]:
    base = {
        "id": "user-adult-1",
        "email": "adult@example.com",
        "full_name": "Adult One",
        "role": "horse_owner",
        "barn_id": "barn-1",
        "account_status": "active",
    }
    base.update(overrides)
    return base


def test_adult_self_delete_happy_path():
    db = _FakeDB()
    user = _adult()
    db.users.rows.append(dict(user))
    client = _client(db, user)

    resp = client.post("/api/account/delete", json={"confirm": True, "reason": "no longer needed"})
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["ok"] is True
    assert body["user_id"] == "user-adult-1"

    stored = db.users.rows[0]
    assert stored["account_status"] == "deleted"
    assert stored["email"] == "deleted-user-adult-1@deleted.equinesync.invalid"
    assert stored["full_name"] == "Deleted User"
    assert stored["password_hash"] != None and stored["password_hash"] != ""

    # The module fixture also isolates audit.record's default database.


def test_delete_requires_confirm_flag():
    db = _FakeDB()
    user = _adult()
    db.users.rows.append(dict(user))
    client = _client(db, user)

    resp = client.post("/api/account/delete", json={})
    assert resp.status_code == 422
    assert db.users.rows[0]["account_status"] == "active"


def test_minor_cannot_self_delete():
    db = _FakeDB()
    minor = _adult(id="user-minor-1", email="minor@example.com", role="rider")
    db.users.rows.append(dict(minor))
    db.student_profiles.rows.append({
        "id": "student-1",
        "linked_user_id": "user-minor-1",
        "barn_id": "barn-1",
        "birthdate": "2015-01-01",  # under 13 as of any reasonable "as_of" in this test suite's era
    })
    client = _client(db, minor)

    resp = client.post("/api/account/delete", json={"confirm": True})
    assert resp.status_code == 409
    detail = resp.json()["detail"]
    assert detail["code"] == "minor_requires_guardian_action"
    assert db.users.rows[0]["account_status"] == "active"


def test_guardian_assisted_deletion_of_linked_minor_succeeds():
    db = _FakeDB()
    guardian = _adult(id="user-guardian-1", email="guardian@example.com", role="parent")
    minor = _adult(id="user-minor-1", email="minor@example.com", role="rider")
    db.users.rows.extend([dict(guardian), dict(minor)])
    db.student_profiles.rows.append({
        "id": "student-1",
        "linked_user_id": "user-minor-1",
        "barn_id": "barn-1",
        "birthdate": "2012-01-01",
    })
    db.guardian_links.rows.append({
        "id": "link-1",
        "student_profile_id": "student-1",
        "guardian_user_id": "user-guardian-1",
        "barn_id": "barn-1",
        "status": "active",
    })
    client = _client(db, guardian)

    resp = client.post("/api/account/user-minor-1/delete", json={"confirm": True, "reason": "guardian request"})
    assert resp.status_code == 200, resp.text

    stored_minor = next(r for r in db.users.rows if r["id"] == "user-minor-1")
    assert stored_minor["account_status"] == "deleted"
    stored_guardian = next(r for r in db.users.rows if r["id"] == "user-guardian-1")
    assert stored_guardian["account_status"] == "active"  # only the target was deleted


def test_non_guardian_non_admin_cannot_delete_someone_else():
    db = _FakeDB()
    bystander = _adult(id="user-bystander-1", role="horse_owner")
    other = _adult(id="user-other-1", role="horse_owner")
    db.users.rows.extend([dict(bystander), dict(other)])
    client = _client(db, bystander)

    resp = client.post("/api/account/user-other-1/delete", json={"confirm": True})
    assert resp.status_code == 403
    assert db.users.rows[1]["account_status"] == "active"


def test_sole_active_guardian_cannot_self_delete():
    db = _FakeDB()
    guardian = _adult(id="user-guardian-1", role="parent")
    db.users.rows.append(dict(guardian))
    db.guardian_links.rows.append({
        "id": "link-1",
        "student_profile_id": "student-1",
        "guardian_user_id": "user-guardian-1",
        "status": "active",
    })
    client = _client(db, guardian)

    resp = client.post("/api/account/delete", json={"confirm": True})
    assert resp.status_code == 409
    assert resp.json()["detail"]["code"] == "sole_active_guardian"
    assert db.users.rows[0]["account_status"] == "active"


def test_guardian_with_coguardian_can_self_delete():
    db = _FakeDB()
    guardian = _adult(id="user-guardian-1", role="parent")
    db.users.rows.append(dict(guardian))
    db.guardian_links.rows.append({
        "id": "link-1", "student_profile_id": "student-1",
        "guardian_user_id": "user-guardian-1", "status": "active",
    })
    db.guardian_links.rows.append({
        "id": "link-2", "student_profile_id": "student-1",
        "guardian_user_id": "user-coguardian-2", "status": "active",
    })
    client = _client(db, guardian)

    resp = client.post("/api/account/delete", json={"confirm": True})
    assert resp.status_code == 200, resp.text
    assert db.users.rows[0]["account_status"] == "deleted"


def test_sole_barn_admin_cannot_self_delete():
    db = _FakeDB()
    admin = _adult(id="user-admin-1", role="admin")
    db.users.rows.append(dict(admin))
    client = _client(db, admin)

    resp = client.post("/api/account/delete", json={"confirm": True})
    assert resp.status_code == 409
    assert resp.json()["detail"]["code"] == "sole_barn_admin"


def test_barn_admin_with_co_admin_can_self_delete():
    db = _FakeDB()
    admin = _adult(id="user-admin-1", role="admin")
    co_admin = _adult(id="user-admin-2", role="admin")
    db.users.rows.extend([dict(admin), dict(co_admin)])
    client = _client(db, admin)

    resp = client.post("/api/account/delete", json={"confirm": True})
    assert resp.status_code == 200, resp.text


def test_export_excludes_password_hash_and_includes_account(fake_db):
    db = fake_db
    user = _adult(password_hash="super-secret-hash")
    db.users.rows.append(dict(user))
    client = _client(db, user)

    resp = client.get("/api/account/export")
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert "password_hash" not in body["account"]
    assert body["account"]["email"] == "adult@example.com"
    assert "generated_at" in body
    assert "note" in body


@pytest.mark.parametrize("field, value", [
    ("_id", "synthetic-storage-id"),
    ("password_hash", "invalid-synthetic-password-verifier"),
    ("mfa_secret", "invalid-synthetic-totp-seed"),
    ("mfa_pending_secret", "invalid-synthetic-pending-seed"),
    ("mfa_recovery_hashes", ["invalid-synthetic-recovery-verifier"]),
    ("mfa_trusted_devices", [{"hash": "invalid-synthetic-device-verifier", "ip": "192.0.2.1"}]),
    ("session_version", 3),
    ("password_reset_session_version", 2),
    ("_editor_command_proofs", {"synthetic": "internal-receipt"}),
    ("_privileged_session", {"synthetic": "internal-verdict"}),
    ("future_internal_field", "synthetic-unknown-value"),
    ("via_invite_id", "synthetic-invite-id"),
    ("previous_workspace_id", "synthetic-previous-id"),
    ("joined_barn_at", "2026-10-01T12:00:00Z"),
    ("joined_via_invite_id", "synthetic-invite-id"),
    ("joined_via_request_id", "synthetic-request-id"),
    ("mfa_enabled", False),
    ("mfa_enrolled_at", "2026-10-01T12:00:00Z"),
], ids=lambda value: None if isinstance(value, str) else type(value).__name__)
def test_export_excludes_credentials_internal_and_unknown_fields(fake_db, field, value):
    # Deliberately invalid synthetic material; no credentials or live exports.
    user = _adult(**{field: value})
    fake_db.users.rows.append(deepcopy(user))
    original = deepcopy(user)
    with _client(fake_db, user) as client:
        response = client.get("/api/account/export")
    assert response.status_code == 200
    assert response.json()["account"] == _adult()
    assert user == original
    assert fake_db.users.rows == [original]


def test_export_preserves_known_profile_and_consent_without_mutating_input(fake_db):
    profile = {
        "horse_name": "Synthetic Horse", "horse_relationship": "owner",
        "horse_breed": "Test breed", "horse_age": "9", "discipline": "Dressage",
        "skill_level": "Novice", "goals": "Learning", "specialties": "Training",
        "years_experience": "3", "certifications": "Test certificate",
        "stall_capacity": 0, "boarding_options": "Pasture", "service_radius_miles": 20,
        "bio": "Synthetic profile", "facility_or_provider_name": "Synthetic Barn",
        "facility_or_provider_contact": "Test Contact", "relationship_to_horse": "owner",
        "rider_name": "Test Rider", "barn_name": "Synthetic Barn", "service_type": "farrier",
        "facility_association": "Synthetic Barn", "display_name": "Test Trainer",
        "facility_affiliation": "Synthetic Barn", "service_area": "Test county",
        "role_type": "independent", "facility_name": "Synthetic Barn",
        "facility_address": "1 Test Lane", "facility_role": "owner",
        "provider_type": "farrier", "billing_identity": "business",
        "credential_license": "synthetic-license", "lesson_program": False,
        "lesson_disciplines_taught": ["dressage"], "provider_type_detail": "Test service",
        "facility_point_of_contact": "Test Contact", "facility_or_trainer_phone": "555-0100",
        "facility_city": "Test City", "facility_state": "TX",
        "ownership_interest": "Learning", "connection_description": "Test participant",
        "facility_services": ["boarding", "riding_lessons_english"],
        "facility_services_other": None, "lesson_disciplines_western": [],
        "lesson_disciplines_english": ["dressage"],
        "lesson_disciplines_combination": "dressage, trail",
    }
    consent = {
        "terms_version": "2026-09-14", "privacy_version": "2026-09-14",
        "terms_accepted_at": "2026-10-01T12:00:00Z",
        "privacy_accepted_at": "2026-10-01T12:00:00Z",
        "source": "marketplace_signup", "ip": "192.0.2.1",
    }
    expected = _adult(
        phone=None, location="Test City", country="US", state="TX",
        role_status="active", email_verified=False, profile_type="horse_owner",
        enrollment_path="individual_horse_owner", birthdate=None, minor_status=None,
        membership_tier="free", subscription_plan_code="free",
        subscription_customer_type="individual_owner", subscription_status="free",
        subscription_updated_at="2026-10-02T12:00:00.000002+00:00",
        subscription_cancelled_at="2026-10-01T12:00:00.000001+00:00",
        trial_expires_at=None, limited_trial_expires_at=None, trial_used=False,
        signup_source="marketplace", created_at="2026-10-01T12:00:00Z",
        updated_at="2026-10-02T12:00:00Z", deleted_at=None, photo_url=None, workspace="private",
        profile=profile, signup_consent=consent,
    )
    user = deepcopy(expected)
    user["profile"]["future_private_field"] = {"synthetic": "excluded"}
    user["signup_consent"]["future_private_field"] = "excluded"
    original = deepcopy(user)
    fake_db.users.rows.append(deepcopy(user))
    exported = asyncio.run(export_user_data(fake_db, user))
    assert exported["account"] == expected
    # User-row timestamps must survive even without separate subscription rows.
    assert exported["subscription_history"] == {"subscriptions": [], "store_billing_events": []}
    assert user == original
    assert fake_db.users.rows == [original]
    # The exported containers must not alias the authenticated input.
    exported["account"]["profile"]["facility_services"].append("other")
    exported["account"]["signup_consent"]["source"] = "changed export"
    assert user == original
    assert fake_db.users.rows == [original]


@pytest.mark.parametrize("nested", [None, {}])
def test_export_preserves_null_and_empty_profile_shapes(fake_db, nested):
    user = _adult(profile=deepcopy(nested), signup_consent=deepcopy(nested))
    result = asyncio.run(export_user_data(fake_db, user))
    assert result["account"] == user


@pytest.mark.parametrize("overrides, expected", [
    ({"phone": {"future_secret": "excluded"}}, {}),
    ({"subscription_updated_at": {"future_secret": "excluded"}}, {}),
    ({"subscription_cancelled_at": ["unexpected container"]}, {}),
    ({"profile": ["unexpected container"]}, {}),
    ({"signup_consent": "unexpected value"}, {}),
    ({"profile": {"display_name": {"future_secret": "excluded"}}}, {"profile": {}}),
    ({"profile": {"facility_services": ["boarding", {"future_secret": "excluded"}]}}, {"profile": {}}),
    ({"signup_consent": {"source": ["unexpected container"]}}, {"signup_consent": {}}),
])
def test_export_omits_malformed_containers_in_allowed_fields(fake_db, overrides, expected):
    user = _adult(**overrides)
    original = deepcopy(user)
    result = asyncio.run(export_user_data(fake_db, user))
    assert result["account"] == _adult(**expected)
    assert user == original


@pytest.mark.parametrize("field,value", [("primary_owner_id", "SELF"), ("secondary_owner_ids", ["SELF"]), ("owner_user_ids", ["SELF"])])
def test_export_names_a_horse_the_person_co_owns_and_no_other(fake_db, field, value):
    user = _adult()
    named = [user["id"]] if isinstance(value, list) else user["id"]
    fake_db.horses.rows.extend([{"id": "horse-1", "name": "Mine", "barn_id": "barn-1", "owner_id": "someone", field: named},
                                {"id": "horse-2", "name": "Theirs", "barn_id": "barn-1", "owner_id": "someone", "trainer_id": user["id"]}])
    result = asyncio.run(export_user_data(fake_db, user))
    assert result["horses_owned_reference"] == [{"id": "horse-1", "name": "Mine"}]


def test_export_preserves_envelope_records_and_repeated_request_audit(fake_db):
    user = _adult()
    fake_db.users.rows.append(deepcopy(user))
    owner = {"id": "owner-1", "barn_id": "barn-1", "user_id": user["id"]}
    fake_db.owners.rows.append(dict(owner))
    fake_db.horses.rows.append({
        "id": "horse-1", "name": "Synthetic Horse", "barn_id": "barn-1",
        "owner_user_id": user["id"], "unrelated_detail": "not in horse reference",
    })
    with _client(fake_db, user) as client:
        first = client.get("/api/account/export")
        second = client.get("/api/account/export")
    assert first.status_code == second.status_code == 200
    for response in (first, second):
        body = response.json()
        assert set(body) == {
            "generated_at", "account", "owners", "riders", "invoices",
            "student_profiles", "guardian_links", "guardian_workflow_consents",
            "incidents", "horses_owned_reference", "audit_log_about_me",
            "subscription_history", "note", "cut_off",
        }
        # Messages are not part of the export yet (lead, 12 Nov 2026); every section says whether it was cut off.
        assert body["cut_off"] == dict.fromkeys(["owners", "riders", "invoices", "student_profiles", "guardian_links",
                                                 "guardian_workflow_consents", "incidents", "horses_owned_reference",
                                                 "audit_log_about_me", "subscription_history", "owner_tack",
                                                 "recurring_orders", "report_settings", "provider_credentials",
                                                 "emergency_care_clause_approvals",
                                                 "emergency_care_clause_approvals_about_me",
                                                 "assistant_daily_counts", "assistant_answer_reports"], False)
        assert body["account"] == user
        assert body["owners"] == [owner]
        assert body["horses_owned_reference"] == [{"id": "horse-1", "name": "Synthetic Horse"}]
        assert body["subscription_history"] == {"subscriptions": [], "store_billing_events": []}
    assert len(fake_db.audit_log.rows) == 2
    for row in fake_db.audit_log.rows:
        assert row["action"] == "account.export_requested"
        assert row["actor_user_id"] == user["id"]
        assert row["resource_id"] == user["id"]
        assert row["barn_id"] == user["barn_id"]
    assert first.json()["audit_log_about_me"] == []
    assert len(second.json()["audit_log_about_me"]) == 1
    assert fake_db.users.rows == [user]


def test_a_persons_own_tack_list_is_exported_and_goes_with_a_deleted_account(fake_db):
    """B7 phase 1: owner tack is owner-scoped personal data (core/owner_tack.py)."""
    db = fake_db
    user = _adult()
    db.users.rows.append(dict(user))
    db.owner_tack_items.rows.append({"id": "otk_1", "owner_user_id": "user-adult-1", "name": "My saddle"})
    db.owner_tack_items.rows.append({"id": "otk_2", "owner_user_id": "someone-else", "name": "Their bridle"})
    client = _client(db, user)
    body = client.get("/api/account/export").json()
    assert [t["id"] for t in body["owner_tack"]] == ["otk_1"]
    assert client.post("/api/account/delete", json={"confirm": True, "reason": "leaving"}).status_code == 200
    assert [t["id"] for t in db.owner_tack_items.rows] == ["otk_2"]


def test_a_persons_recurring_orders_are_exported_and_go_with_a_deleted_account(fake_db):
    """B7 phase 4: Recurring orders are owner-scoped personal data (core/consumable_recommendations.py)."""
    db = fake_db
    user = _adult()
    db.users.rows.append(dict(user))
    db.recurring_orders.rows.append({"id": "ro_1", "owner_user_id": "user-adult-1", "item_name": "Joint supplement"})
    db.recurring_orders.rows.append({"id": "ro_2", "owner_user_id": "someone-else", "item_name": "Their feed"})
    client = _client(db, user)
    body = client.get("/api/account/export").json()
    assert [o["id"] for o in body["recurring_orders"]] == ["ro_1"]
    assert client.post("/api/account/delete", json={"confirm": True, "reason": "leaving"}).status_code == 200
    assert [o["id"] for o in db.recurring_orders.rows] == ["ro_2"]


class _StripeFromRows:
    """Stripe as the fake DB's rows describe it: the assisted path now reads Stripe itself (lead, 12 Nov 2026)."""
    def __init__(self, db):
        self.db = db
        no_sessions = type("S", (), {"list": lambda _s, params=None, options=None: {"data": [], "has_more": False}})()
        no_items = type("I", (), {"list": lambda _s, params=None, options=None: {"data": [], "has_more": False}})()
        self.v1 = type("V1", (), {"subscriptions": self, "checkout": type("C", (), {"sessions": no_sessions})(),
                                  "invoice_items": no_items})()

    def list(self, params=None, options=None):
        return {"data": [], "has_more": False}

    def retrieve(self, sid, params=None, options=None):
        row = next(r for r in self.db.subscriptions.rows if r.get("stripe_subscription_id") == sid)
        return {"id": sid, "status": row.get("status"), "cancel_at_period_end": row.get("cancel_at_period_end"),
                "cancel_at": None, "current_period_end": None}


@pytest.fixture
def stripe_rows(monkeypatch):
    monkeypatch.setenv("STRIPE_API_KEY", "sk_test_lifecycle")
    def install(db):
        monkeypatch.setattr("routes.account.stripe_client", lambda *a, **k: _StripeFromRows(db))
    return install


def test_a_barn_admin_cannot_delete_a_member_whose_card_plan_can_still_charge(stripe_rows):
    """Lead, 12 Nov 2026: an account is never deleted while it can still be charged, and only its owner's own deletion
    cancels the plan. Another person's deletion is refused until the plan is cancelled."""
    db = _FakeDB()
    stripe_rows(db)
    admin = _adult(id="user-admin-1", role="admin")
    member = _adult(id="user-member-1", email="member@example.com", role="horse_owner")
    db.users.rows.extend([dict(admin), dict(member)])
    db.subscriptions.rows.append({"id": "sub_m", "stripe_subscription_id": "sub_m", "owner_user_id": "user-member-1",
                                  "barn_id": "barn-1", "status": "active", "cancel_at_period_end": False})
    client = _client(db, admin)

    resp = client.post("/api/account/user-member-1/delete", json={"confirm": True})
    assert resp.status_code == 409, resp.text
    assert resp.json()["detail"]["code"] == "subscription_in_force"
    assert next(r for r in db.users.rows if r["id"] == "user-member-1")["account_status"] == "active"
    db.subscriptions.rows[0]["cancel_at_period_end"] = True     # set to end at the period's close: no more charges
    assert client.post("/api/account/user-member-1/delete", json={"confirm": True}).status_code == 200


def test_a_barn_admin_cannot_delete_a_member_whose_store_subscription_keeps_renewing():
    """Only the holder can cancel at the App Store or Google Play, so another person's deletion waits for that."""
    db = _FakeDB()
    admin = _adult(id="user-admin-1", role="admin")
    member = _adult(id="user-member-2", email="member2@example.com", role="horse_owner")
    db.users.rows.extend([dict(admin), dict(member)])
    db.subscriptions.rows.append({"id": "sub_store", "billing_provider": "apple", "store": "app_store",
                                  "owner_user_id": "user-member-2", "status": "active", "cancel_at_period_end": False})
    resp = _client(db, admin).post("/api/account/user-member-2/delete", json={"confirm": True})
    assert resp.status_code == 409, resp.text
    assert resp.json()["detail"]["code"] == "store_subscription_in_force"
    assert "only the account holder can cancel" in resp.json()["detail"]["message"]
    assert next(r for r in db.users.rows if r["id"] == "user-member-2")["account_status"] == "active"


def test_a_guardian_cannot_delete_a_linked_minor_whose_card_plan_can_still_charge(stripe_rows):
    db = _FakeDB()
    stripe_rows(db)
    guardian = _adult(id="user-guardian-9", email="g9@example.com", role="parent")
    minor = _adult(id="user-minor-9", email="m9@example.com", role="rider")
    db.users.rows.extend([dict(guardian), dict(minor)])
    db.student_profiles.rows.append({"id": "student-9", "linked_user_id": "user-minor-9", "barn_id": "barn-1",
                                     "birthdate": "2012-01-01"})
    db.guardian_links.rows.append({"id": "link-9", "student_profile_id": "student-9", "guardian_user_id": "user-guardian-9",
                                   "barn_id": "barn-1", "status": "active"})
    db.subscriptions.rows.append({"id": "sub_m9", "stripe_subscription_id": "sub_m9", "owner_user_id": "user-minor-9",
                                  "status": "trialing", "cancel_at_period_end": False})
    resp = _client(db, guardian).post("/api/account/user-minor-9/delete", json={"confirm": True})
    assert resp.status_code == 409 and resp.json()["detail"]["code"] == "subscription_in_force"
    assert resp.json()["detail"]["message"] == ("This account has a plan that can still be charged, so it was not "
                                                "deleted. The account holder must cancel it first, or email "
                                                "support@equine-sync.com.")


def test_a_guardian_cannot_delete_a_linked_minor_whose_store_subscription_keeps_renewing():
    db = _FakeDB()
    guardian = _adult(id="user-guardian-8", email="g8@example.com", role="parent")
    minor = _adult(id="user-minor-8", email="m8@example.com", role="rider")
    db.users.rows.extend([dict(guardian), dict(minor)])
    db.student_profiles.rows.append({"id": "student-8", "linked_user_id": "user-minor-8", "barn_id": "barn-1",
                                     "birthdate": "2012-01-01"})
    db.guardian_links.rows.append({"id": "link-8", "student_profile_id": "student-8", "guardian_user_id": "user-guardian-8",
                                   "barn_id": "barn-1", "status": "active"})
    db.subscriptions.rows.append({"id": "sub_store8", "billing_provider": "google", "store": "play_store",
                                  "owner_user_id": "user-minor-8", "status": "active", "cancel_at_period_end": False})
    resp = _client(db, guardian).post("/api/account/user-minor-8/delete", json={"confirm": True})
    assert resp.status_code == 409 and resp.json()["detail"]["code"] == "store_subscription_in_force"
    assert next(r for r in db.users.rows if r["id"] == "user-minor-8")["account_status"] == "active"


def test_a_barn_admin_cannot_delete_a_manager_who_pays_for_the_barns_plan(stripe_rows):
    """A facility checkout records the buyer as owner_user_id: deleting them would leave the barn's plan on their card."""
    db = _FakeDB()
    stripe_rows(db)
    admin = _adult(id="user-admin-7", role="admin")
    manager = _adult(id="user-manager-7", email="mgr7@example.com", role="barn_manager")
    db.users.rows.extend([dict(admin), dict(manager)])
    db.subscriptions.rows.append({"id": "sub_barn7", "stripe_subscription_id": "sub_barn7", "owner_user_id": "user-manager-7",
                                  "barn_id": "barn-1", "status": "active", "cancel_at_period_end": False})
    resp = _client(db, admin).post("/api/account/user-manager-7/delete", json={"confirm": True})
    assert resp.status_code == 409 and resp.json()["detail"]["code"] == "subscription_in_force"
    assert next(r for r in db.users.rows if r["id"] == "user-manager-7")["account_status"] == "active"
