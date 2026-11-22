"""FF-01-R008 / FF-01-AC008: separate administration, in process, so the gate runs it.

FF-01-AC008: "Morgan is facility administrator without platform role. Open Settings and attempt platform deep
link. Facility settings available; platform request denied without platform records or counts."

The older proofs of this (test_admin_portal_admin1.py::test_role_admin_barn_admin_does_not_inherit_platform_access,
test_admin_portal_admin4.py) are live-only (live_test_allowlist.txt), so the known-failure gate never runs them.
This file uses the real application and a real signed token for a seeded facility administrator: barn role
"admin", no platform_role. It walks every GET route under /api/admin, so a new platform read can't slip past.
"""
from __future__ import annotations

import json
import re
import uuid
from datetime import datetime, timezone

from fastapi.routing import APIRoute

from core.auth import create_token

BARN = "ff01r008_barn"
SETTINGS_READS = ("/api/account/context", "/api/pulse/visibility-policy")
# A refusal may carry a message, a machine code and the step a person should take; nothing about anyone else.
REFUSAL_KEYS = {"detail"}
REFUSAL_DETAIL_KEYS = {"code", "message", "detail", "reason", "error", "required", "action"}


def _facility_admin(db):
    user_id = f"ff01r008_{uuid.uuid4().hex}"
    db.users.insert_one({
        "id": user_id, "email": f"{user_id}@example.test", "full_name": "Morgan Facility Admin",
        "role": "admin", "barn_id": BARN, "email_verified": True,
        "created_at": datetime.now(timezone.utc).isoformat(),
        # Deliberately no platform_role.
    })
    db.barns.insert_one({"id": BARN, "name": "Cedar Barn", "created_at": datetime.now(timezone.utc).isoformat()})
    return {"Authorization": f"Bearer {create_token(user_id, 'admin', BARN)}"}


def _required_query(route: APIRoute) -> dict:
    """Fill each required query parameter, so the request reaches the route's gate instead of stopping at a 422."""
    params = {}
    for param in route.dependant.query_params:
        info = getattr(param, "field_info", None)
        if info is not None and info.is_required():
            params[param.alias or param.name] = "ff01r008-probe"
    return params


def _platform_reads(app):
    reads = {}
    for route in app.routes:
        if isinstance(route, APIRoute) and "GET" in route.methods and route.path.startswith("/api/admin"):
            reads[re.sub(r"\{[^}]+\}", "ff01r008-probe", route.path)] = _required_query(route)
    return dict(sorted(reads.items()))


def _discloses_nothing(body) -> bool:
    """Only a refusal: a top-level "detail" that is text or a small object of codes and words, never a list or
    a number (a record, a row or a count)."""
    if not isinstance(body, dict) or set(body) - REFUSAL_KEYS or "detail" not in body:
        return False
    detail = body["detail"]
    if isinstance(detail, str):
        return not re.search(r"\d{2,}", detail)
    if isinstance(detail, dict):
        return set(detail) <= REFUSAL_DETAIL_KEYS and all(isinstance(v, (str, bool)) or v is None for v in detail.values())
    return False


def test_ac008_a_facility_admin_without_a_platform_role_opens_facility_settings(client, isolated_app_database):
    headers = _facility_admin(isolated_app_database)
    for path in SETTINGS_READS:
        response = client.get(path, headers=headers)
        assert response.status_code == 200, f"{path} -> {response.status_code}: {response.text[:300]}"


def test_ac008_every_platform_read_refuses_a_facility_admin_and_discloses_nothing(app, client, isolated_app_database):
    headers = _facility_admin(isolated_app_database)
    reads = _platform_reads(app)
    # The walk must cover the portal and the legacy /api/admin surfaces, not a handful of routes.
    assert len(reads) >= 60, f"only {len(reads)} platform reads found"
    assert any(path.startswith("/api/admin/portal/") for path in reads)
    assert any(path.startswith("/api/admin/billing/") for path in reads)

    problems = []
    for path, query in reads.items():
        response = client.get(path, headers=headers, params=query)
        if response.status_code < 400:
            problems.append(f"{path} answered {response.status_code}")
            continue
        try:
            body = response.json()
        except json.JSONDecodeError:
            body = None
        if response.status_code not in (401, 403, 404) or not _discloses_nothing(body):
            problems.append(f"{path} -> {response.status_code}: {response.text[:200]}")
    assert not problems, "platform reads a facility admin reached or that disclosed more than a refusal:\n" + "\n".join(problems)


def test_ac008_the_portal_refusal_names_the_platform_role_not_any_record(client, isolated_app_database):
    headers = _facility_admin(isolated_app_database)
    response = client.get("/api/admin/portal/me", headers=headers)
    assert response.status_code == 403
    assert _discloses_nothing(response.json())
    assert "platform" in json.dumps(response.json()).lower()
