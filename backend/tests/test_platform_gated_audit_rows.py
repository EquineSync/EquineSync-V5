"""Audit rows written by a request that passed the platform-role gate.

core/permissions.require_platform_role marks the request when it passes (core.logging_config.mark_platform_gated). The
mark holds the request's own audit correlation id, which RequestContextMiddleware makes fresh for every request: a later
request never carries it, and work the request starts (a task made with create_task, a background task) keeps it.
core.audit.build_entry files a marked request's row that names no barn with the platform
(core.audit.PLATFORM_AUDIT_BARN_ID). A row that names its barn keeps it, and a request that never passed the gate, or
failed it, files in the barn of the account that acted, as before. Rows of the actions that only platform-gated
requests write (core/audit_barn_view.PLATFORM_ONLY_ACTIONS), filed before this in the barn of the account that acted,
are left out of a barn reader's ``GET /api/audit-logs``; the barn's own rows of any other name are still served.

Real app and Mongo, except the test of started work: no platform route starts audited work today, so that test runs the
real middleware, gate and entry builder in a small app of its own.
"""
from __future__ import annotations

import asyncio
import contextvars
import time
import uuid

import pytest
from fastapi import BackgroundTasks, FastAPI
from fastapi.testclient import TestClient

from core import audit
from core.auth import create_token
from core.logging_config import audit_correlation_var
from core.middleware import RequestContextMiddleware
from core.permissions import require_platform_role
from privileged_session_support import establish_privileged_session, proven

BARN, OTHER = "pgate-barn", "pgate-other"
STAFF, NOBARN, MANAGER, VET, CUSTOMER, PENDING = (
    "pgate-staff", "pgate-nobarn", "pgate-manager", "pgate-vet", "pgate-customer", "pgate-pending")
PLATFORM = audit.PLATFORM_AUDIT_BARN_ID

CLAIM = {"kind": "veterinary_license", "credential_label": "Veterinary licence", "issuer": "Synthetic State Board",
         "jurisdiction": "us-ky", "license_number": "SYN-0001", "claimed_expires_at": "2030-12-31"}
VERIFY = {"source": "https://board.example.invalid/lookup (synthetic)", "identity_match": True,
          "authority_status_seen": "Active", "evidence_note": "Synthetic rehearsal record"}


def _person(uid, role, barn, **extra):
    row = {"id": uid, "email": f"{uid}@example.invalid", "full_name": uid.title(), "role": role,
           "email_verified": True, "account_status": "active", "role_status": "active", **extra}
    if barn is not None:
        row["barn_id"] = barn
    return row


def _seed(db):
    db.barns.insert_many([{"id": BARN, "name": "Gate barn", "status": "active"},
                          {"id": OTHER, "name": "Other barn", "status": "active"}])
    db.users.insert_many([
        _person(STAFF, "admin", BARN, platform_role="super_admin"),
        _person(NOBARN, "admin", None, platform_role="super_admin"),
        _person(MANAGER, "barn_manager", BARN),
        _person(VET, "veterinarian", BARN),
        _person(CUSTOMER, "horse_owner", OTHER),
        _person(PENDING, "trainer", OTHER, role_status="pending_review"),
    ])
    db.account_memberships.insert_one({"id": f"member-{VET}", "user_id": VET, "account_id": BARN, "barn_id": BARN,
                                       "account_type": "facility", "role": "veterinarian", "role_status": "active",
                                       "membership_status": "active"})


def _staff(db, uid=STAFF):
    return {"Authorization": "Bearer " + establish_privileged_session(db, uid, role="admin")}


def _member(uid, role):
    return {"Authorization": "Bearer " + create_token(uid, role, BARN), "X-Active-Barn": BARN}


def _barns(db, **query):
    return [row.get("barn_id") for row in db.audit_log.find(query).sort("ts", 1)]


def _eventually(db, **query):
    """A denial is written by a task the gate schedules, so it can land just after the response."""
    deadline = time.monotonic() + 5
    while not db.audit_log.count_documents(query) and time.monotonic() < deadline:
        time.sleep(0.05)
    return _barns(db, **query)


def _served(client, headers, **params):
    got = client.get("/api/audit-logs", headers=headers, params={"limit": 200, **params})
    assert got.status_code == 200, got.text
    return got.json()


def test_a_platform_read_is_filed_with_the_platform_and_the_barn_requests_after_it_stay_in_the_barn(
        client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    assert client.get("/api/admin/portal/me", headers=_staff(db)).status_code == 200

    assert _barns(db, action="admin.portal.me", actor_user_id=STAFF) == [PLATFORM]
    manager = _member(MANAGER, "barn_manager")
    assert "admin.portal.me" not in {row["action"] for row in _served(client, manager)["items"]}
    # The barn's own requests on the same client, after the platform one, file in the barn as before: the manager's
    # read of the log, and the denial of the manager's try at the platform route (a gate that fails sets no mark).
    assert _barns(db, action="audit_logs.view", actor_user_id=MANAGER) == [BARN]
    assert client.get("/api/admin/portal/me", headers=manager).status_code == 403
    assert _eventually(db, action="permission.denied", actor_user_id=MANAGER) == [BARN]
    # Staff whose session is not a proven privileged one fail the gate at its session step, and set no mark either.
    unproven = {"Authorization": "Bearer " + create_token(STAFF, "admin", BARN)}
    assert client.get("/api/admin/portal/me", headers=unproven).status_code == 403
    assert _eventually(db, action="permission.denied", actor_user_id=STAFF) == [BARN]


def test_a_platform_read_by_staff_with_no_barn_is_filed_with_the_platform_not_the_primary_barn(
        client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    assert client.get("/api/admin/portal/me", headers=_staff(db, NOBARN)).status_code == 200

    assert _barns(db, action="admin.portal.me", actor_user_id=NOBARN) == [PLATFORM]


@pytest.fixture
def credentials(monkeypatch):
    monkeypatch.setenv("PROVIDER_FEATURES", "credentials")


def test_a_platform_decision_is_filed_with_the_platform_and_the_providers_own_claims_stay_in_the_barn(
        client, isolated_app_database, credentials):
    db = isolated_app_database
    _seed(db)
    vet = _member(VET, "veterinarian")
    made = client.post("/api/service-provider/credentials", headers=vet, json=CLAIM)
    assert made.status_code == 200, made.text
    decided = client.post(f"/api/admin/provider-credentials/{made.json()['id']}/decision", headers=_staff(db),
                          json={"action": "verify", "expected_revision": 0, **VERIFY})
    assert decided.status_code == 200, decided.text
    again = client.post("/api/service-provider/credentials", headers=vet,
                        json={**CLAIM, "license_number": "SYN-0002"})
    assert again.status_code == 200, again.text

    assert _barns(db, action="provider_credential.verify") == [PLATFORM]
    # The same file's provider routes pass no platform gate: both claims, one before the decision and one after it,
    # stay in the provider's barn.
    assert _barns(db, action="provider_credential.claimed") == [BARN, BARN]


def test_an_admin_action_claim_is_filed_with_the_platform_and_a_row_that_names_its_barn_keeps_it(
        client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    staff = _staff(db)
    suspended = client.post(f"/api/admin/portal/users/{CUSTOMER}/suspend",
                            headers={**staff, "Idempotency-Key": "suspend-" + uuid.uuid4().hex[:12]})
    assert suspended.status_code == 200, suspended.text
    approved = client.post(f"/api/admin/review-queue/{PENDING}/approve", headers=staff)
    assert approved.status_code == 200, approved.text

    claimed = _barns(db, resource_id=CUSTOMER, action={"$regex": r"^admin\.user\.suspend"})
    assert claimed and set(claimed) == {PLATFORM}
    # The review decision names the barn of the account it decides, and keeps it.
    assert _barns(db, action="admin.review_queue.approved") == [OTHER]


def test_work_a_platform_request_starts_is_filed_with_the_platform_and_the_next_request_is_not():
    staff = proven({"id": STAFF, "role": "admin", "barn_id": BARN, "platform_role": "super_admin"})
    filed = []

    async def entry(label):
        filed.append((label, audit.build_entry(action="pgate.work", user=staff)["barn_id"]))

    app = FastAPI()

    @app.get("/gated")
    async def gated(background: BackgroundTasks):
        require_platform_role(staff, "super_admin")
        await asyncio.create_task(entry("task"))
        background.add_task(entry, "background")
        return {}

    @app.get("/open")
    async def open_route(background: BackgroundTasks):
        await asyncio.create_task(entry("task"))
        background.add_task(entry, "background")
        return {}

    local = TestClient(RequestContextMiddleware(app))
    assert local.get("/gated").status_code == 200
    assert local.get("/open").status_code == 200

    assert filed == [("task", PLATFORM), ("background", PLATFORM), ("task", BARN), ("background", BARN)]

    def one_context():
        # A gate passed with no request id marks nothing, and a mark made under one request id is not read under the
        # next one: what a context carried from one request to another would hold.
        require_platform_role(staff, "super_admin")
        seen = [audit.build_entry(action="pgate.work", user=staff)["barn_id"]]
        audit_correlation_var.set("pgate-request-1")
        require_platform_role(staff, "super_admin")
        seen.append(audit.build_entry(action="pgate.work", user=staff)["barn_id"])
        audit_correlation_var.set("pgate-request-2")
        seen.append(audit.build_entry(action="pgate.work", user=staff)["barn_id"])
        return seen

    assert contextvars.copy_context().run(one_context) == [BARN, PLATFORM, BARN]


def test_old_rows_of_platform_only_actions_are_not_served_to_a_barn_reader_and_the_barns_own_rows_are(
        client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    # Rows platform requests filed before in the barn of the account that acted, then the barn's own rows. Names are
    # matched whole: a name that shares a family with a listed one, or that a barn route also writes, is still served.
    old = ["admin.portal.me", "admin.portal.read.horses", "identity_duplicate.viewed", "admin.user.suspend",
           "provider_credential.verify"]
    own = ["horse.created", "provider_credential.claimed", "testimonial_consent.revoked"]
    db.audit_log.insert_many([
        {"id": f"pgate-row-{n}", "action": name, "barn_id": BARN, "actor_user_id": STAFF if name in old else MANAGER,
         "resource_type": "pgate_row", "resource_id": f"pgate-res-{n}", "outcome": "success",
         "ts": f"2026-12-{n + 1:02d}T00:00:00+00:00"}
        for n, name in enumerate(old + own)])

    served = _served(client, _member(MANAGER, "barn_manager"), resource_type="pgate_row")
    assert sorted(row["action"] for row in served["items"]) == sorted(own) and served["total"] == len(own)
    assert _served(client, _member(MANAGER, "barn_manager"), action="admin.portal.me")["total"] == 0
    # A platform reader is still served every row.
    everyone = _served(client, _staff(db), resource_type="pgate_row")
    assert sorted(row["action"] for row in everyone["items"]) == sorted(old + own)
