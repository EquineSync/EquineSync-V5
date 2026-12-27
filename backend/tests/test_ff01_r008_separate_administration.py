"""FF-01-R008 / FF-01-AC008: separate administration, in process, so the gate runs it.

FF-01-AC008: "Morgan is facility administrator without platform role. Open Settings and attempt platform deep
link. Facility settings available; platform request denied without platform records or counts."

The older proofs of this (test_admin_portal_admin1.py::test_role_admin_barn_admin_does_not_inherit_platform_access,
test_admin_portal_admin4.py) are live-only (live_test_allowlist.txt), so the known-failure gate never runs them.
This file uses the real application and a real signed token for a seeded facility administrator: barn role
"admin", no platform_role.

What it proves:
- Every GET route under /api/admin refuses her with the platform-role refusal itself. That rules out a lookup's 404,
  a switched-off route's 404, or the privileged-session (MFA) check standing in for a missing role gate. Each
  request uses her own barn and user ids, where a record would exist, and every dormant switch is on.
- The platform branch of a product read, /api/audit-logs, is not hers: a row hidden from barn readers is neither
  served nor counted.
It does not prove P01-H, the section map enforced on every privileged endpoint, which the lead has scheduled as
three slices.
"""
from __future__ import annotations

import re
import uuid
from datetime import datetime, timezone

import pytest
from fastapi.routing import APIRoute

from core.auth import create_token
from core.permissions import PLATFORM_DENIAL_MESSAGE_PREFIXES

BARN = "ff01r008_barn"
# The platform-role refusals, both decided by has_platform_role before any privileged-session (MFA) check:
# core.permissions.require_platform_role, and routes/admin_billing_actions._require_platform_billing_authority.
PLATFORM_ROLE_REFUSALS = PLATFORM_DENIAL_MESSAGE_PREFIXES + ("Platform billing authority required (",)
SETTINGS_READS = ("/api/account/context", "/api/pulse/visibility-policy")
# Every switch that would otherwise 404 a platform route before its role gate.
SWITCHES = {
    "PROVIDER_FEATURES": "pilot_scorecard,directory,directory_reviews,credentials,testimonial_consents",
    "IDENTITY_FEATURES": "break_glass,duplicate_review",
    "COMMS_FEATURES": "docusign_send",
    "FINANCE_FEATURES": "free_period",   # the free-period reads check their switch first (the lead, accepting #1981)
    "AI_FEATURES": "assistant_chat",   # the AI assistant's reported answers (FD-2026-12-18-01 step 1d)
}


@pytest.fixture
def switches_on(monkeypatch):
    for name, value in SWITCHES.items():
        monkeypatch.setenv(name, value)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _facility_admin(db):
    user_id = f"ff01r008_{uuid.uuid4().hex}"
    db.users.insert_one({
        "id": user_id, "email": f"{user_id}@example.test", "full_name": "Morgan Facility Admin",
        "role": "admin", "barn_id": BARN, "email_verified": True, "created_at": _now(),
        # Deliberately no platform_role.
    })
    db.barns.insert_one({"id": BARN, "name": "Cedar Barn", "created_at": _now()})
    return {"Authorization": f"Bearer {create_token(user_id, 'admin', BARN)}"}, user_id


def _path_value(name: str, user_id: str) -> str:
    """Her own ids where the route names one, so a missing role gate would find a real record, not a 404."""
    lowered = name.lower()
    if "barn" in lowered or "facility" in lowered or "account" in lowered:
        return BARN
    if "user" in lowered:
        return user_id
    return "ff01r008-probe"


def _required_query(route: APIRoute, user_id: str) -> dict:
    """Fill each required query parameter, so the request reaches the route's gate instead of stopping at a 422."""
    params = {}
    for param in route.dependant.query_params:
        info = getattr(param, "field_info", None)
        if info is not None and info.is_required():
            params[param.alias or param.name] = _path_value(param.name, user_id)
    return params


def _platform_reads(app, user_id: str):
    reads = {}
    for route in app.routes:
        if isinstance(route, APIRoute) and "GET" in route.methods and route.path.startswith("/api/admin"):
            path = re.sub(r"\{([^}:]+)(:[^}]*)?\}", lambda m: _path_value(m.group(1), user_id), route.path)
            reads[path] = _required_query(route, user_id)
    return dict(sorted(reads.items()))


def _platform_refusal(response) -> bool:
    """The platform-role gate's own refusal: 403 with its message and nothing else."""
    try:
        body = response.json()
    except ValueError:
        return False
    return (response.status_code == 403 and isinstance(body, dict) and set(body) == {"detail"}
            and isinstance(body["detail"], str) and body["detail"].startswith(PLATFORM_ROLE_REFUSALS))


def test_ac008_a_facility_admin_without_a_platform_role_opens_facility_settings(client, isolated_app_database):
    headers, _ = _facility_admin(isolated_app_database)
    for path in SETTINGS_READS:
        response = client.get(path, headers=headers)
        assert response.status_code == 200, f"{path} -> {response.status_code}: {response.text[:300]}"


def test_ac008_every_platform_read_is_refused_by_the_platform_role_gate(app, client, isolated_app_database, switches_on):
    headers, user_id = _facility_admin(isolated_app_database)
    # Her token works: the refusals below are the role gate's, not a failed sign-in.
    assert client.get("/api/account/context", headers=headers).status_code == 200
    reads = _platform_reads(app, user_id)
    # The walk must cover the portal and the legacy /api/admin surfaces, not a handful of routes.
    assert len(reads) >= 60, f"only {len(reads)} platform reads found"
    assert any(path.startswith("/api/admin/portal/") for path in reads)
    assert any(path.startswith("/api/admin/billing/") for path in reads)

    problems = []
    for path, query in reads.items():
        response = client.get(path, headers=headers, params=query)
        if not _platform_refusal(response):
            problems.append(f"{path} -> {response.status_code}: {response.text[:200]}")
    assert not problems, "platform reads not refused by the platform-role gate for a facility admin:\n" + "\n".join(problems)


def test_ac008_the_platform_branch_of_the_audit_log_is_not_a_facility_admins(client, isolated_app_database):
    headers, _ = _facility_admin(isolated_app_database)
    rows = [
        {"id": "ff01r008_seen", "action": "provider_client_request.created"},
        # core/audit_barn_view.ROWS_HIDDEN_FROM_BARN: served to platform readers only.
        {"id": "ff01r008_hidden", "action": "minor_communication.delivery_resolved"},
    ]
    isolated_app_database.audit_log.insert_many([
        {**row, "resource_type": "provider_client_request", "resource_id": "pcr-1", "barn_id": BARN,
         "outcome": "success", "ts": _now()} for row in rows])
    response = client.get("/api/audit-logs", headers=headers, params={"resource_type": "provider_client_request"})
    assert response.status_code == 200, response.text[:300]
    body = response.json()
    assert [item["id"] for item in body["items"]] == ["ff01r008_seen"]
    assert body["total"] == 1
