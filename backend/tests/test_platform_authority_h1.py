"""FF-42-R001 H1 (APG-01 P01-H, design note #1673): the 25 read and double-gate
rows decided by `core/platform_authority.py`, behind
``IDENTITY_FEATURES=platform_role_matrix``.

With the switch on, each route runs for exactly the roles the matrix lets run it,
and the barn role no longer stands in front of the legacy routes. With it off,
each route runs for exactly the roles the matrix records as today's
(`current_allowed`), double gate included. Both halves are checked over HTTP for
every platform role, a barn admin with no platform role, and no one."""
from __future__ import annotations

import csv
import importlib
import os
import re
import sys
from pathlib import Path
from typing import Any, Dict, Optional

import pytest
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.security import HTTPBearer
from fastapi.testclient import TestClient

BACKEND = Path(__file__).resolve().parents[1]
for p in (BACKEND, BACKEND / "tests"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from privileged_session_support import proven_verdict  # noqa: E402
from test_owner_sees_everything import _RichDB  # noqa: E402

MATRIX = BACKEND.parent / "docs" / "admin_portal" / "APG-01_PERMISSION_MATRIX_D02_D05.csv"
SWITCH = "platform_role_matrix"
PLATFORM = ("super_admin", "platform_admin", "support_admin", "billing_admin", "read_only_auditor")
CODES = {"SA": "super_admin", "PA": "platform_admin", "SUP": "support_admin",
         "BA": "billing_admin", "AUD": "read_only_auditor"}

# The three H1 groups of the matrix's change table (docs/admin_portal/APG-01_PERMISSION_MATRIX_D02_D05.md).
SECTION_READS = (
    "GET /api/admin/portal/users", "GET /api/admin/portal/users/{user_id}", "GET /api/admin/portal/approvals",
    "GET /api/admin/portal/facilities", "GET /api/admin/portal/facilities/{barn_id}",
    "GET /api/admin/retention/runs", "GET /api/admin/retention/legal-holds",
)
AUDITOR_READS = (
    "GET /api/admin/billing/provider-invoices", "GET /api/admin/billing/fee-tiers",
    "GET /api/admin/billing/providers/{user_id}/fee-tier", "GET /api/admin/billing/practices/{practice_id}/fee-tier",
    "GET /api/admin/billing/kyc/accounts", "GET /api/admin/billing/kyc/accounts/{kind}/{account_id}",
    "GET /api/admin/billing/barn-platform-fee", "GET /api/admin/billing/barn-platform-fee/revenue",
    "GET /api/admin/billing/barns/{barn_id}/platform-fee", "GET /api/admin/billing/operations/{operation_id}",
)
DOUBLE_GATE = (
    "GET /api/admin/billing/overview", "GET /api/admin/billing/subscriptions",
    "GET /api/admin/billing/subscriptions/{subscription_id}", "GET /api/admin/billing/stuck-events",
    "GET /api/admin/billing/stuck-emails", "GET /api/admin/barns", "POST /api/admin/subscriptions/email-pass",
    "POST /api/seed",
)
H1 = SECTION_READS + AUDITOR_READS + DOUBLE_GATE


def _pa():
    return importlib.import_module("core.platform_authority")


@pytest.fixture(scope="module")
def rows():
    with MATRIX.open(encoding="utf-8", newline="") as fh:
        return {f"{r['method']} {r['path']}": r for r in csv.DictReader(fh)}


def _today(row) -> Dict[str, Any]:
    """Who runs the route today, read from the matrix's `current_allowed`."""
    cur = row["current_allowed"]
    barn_admin = "barn role=admin" in cur or cur.startswith("barn role (")
    if cur.startswith("barn role ("):  # the seed: the barn role alone decides
        return {"barn_admin": True, "roles": None}
    roles = set(PLATFORM) if "platform any" in cur else {CODES[c] for c in re.findall(r"\b(SA|PA|SUP|BA|AUD)\b", cur)}
    return {"barn_admin": barn_admin, "roles": frozenset(roles)}


# ---------------------------------------------------------------- the switch

def test_h1_enforces_exactly_its_25_rows():
    pa = _pa()
    assert len(H1) == 25 and len(set(H1)) == 25
    assert set(pa.ENFORCED) == set(H1)
    assert set(H1) <= set(pa.AUTHORITY)


def test_the_switch_is_off_unless_identity_features_names_it():
    pa = _pa()
    assert not pa.enabled({})
    assert not pa.enabled({"IDENTITY_FEATURES": "barn_staff_end, break_glass"})
    assert pa.enabled({"IDENTITY_FEATURES": f"barn_staff_end, {SWITCH.upper()} "})


def test_roles_are_the_route_s_own_when_off_and_the_matrix_s_when_on(monkeypatch):
    pa = _pa()
    key = "GET /api/admin/portal/approvals"
    monkeypatch.delenv("IDENTITY_FEATURES", raising=False)
    assert pa.roles(key) == () and pa.roles(key, ("super_admin", "billing_admin")) == ("super_admin", "billing_admin")
    assert pa.barn_role_gate_applies()
    monkeypatch.setenv("IDENTITY_FEATURES", SWITCH)
    assert pa.roles(key) == pa.roles(key, ("billing_admin",)) == ("platform_admin", "super_admin")
    assert not pa.barn_role_gate_applies()
    with pytest.raises(KeyError):  # a route H1 doesn't enforce can't ask for the matrix's roles
        pa.roles("POST /api/admin/portal/users/{user_id}/approve")


# ---------------------------------------------------------------- over HTTP

class _Who:
    user: Optional[Dict[str, Any]] = None


def _client(monkeypatch, who: _Who, seen: Dict[str, list]) -> TestClient:
    from routes import admin as admin_routes
    from routes import admin_billing, admin_billing_actions, retention, subscription_emails
    from routes.admin_portal import build_router as portal_router

    bearer = HTTPBearer(auto_error=False)

    async def get_current_user(creds=Depends(bearer), request: Request = None):
        if who.user is None:
            raise HTTPException(401, "Not authenticated")
        return dict(who.user)

    async def track(*a, **k):
        return None

    async def run_seed(*a, **k):
        return {"seeded": True}

    async def no_pass(*a, **k):
        return {"sent": 0}

    async def record(**kwargs):
        seen["records"].append(kwargs)

    def record_denial(*args, **kwargs):
        seen["denials"].append((args, kwargs))

    async def record_denial_awaited(*args, **kwargs):
        seen["denials"].append((args, kwargs))

    monkeypatch.setattr("core.audit.record", record)
    monkeypatch.setattr("core.audit.record_denial", record_denial)
    monkeypatch.setattr("core.audit.record_denial_awaited", record_denial_awaited)
    monkeypatch.setattr(subscription_emails, "run_subscription_email_pass", no_pass)
    monkeypatch.setenv("ALLOW_SEED_ROUTE", "true")
    db = _RichDB()
    app = FastAPI()
    for router in (portal_router(db=db, get_current_user=get_current_user),
                   retention.build_router(db=db, get_current_user=get_current_user),
                   admin_billing.build_router(db=db, get_current_user=get_current_user),
                   admin_billing_actions.build_router(db=db, get_current_user=get_current_user),
                   subscription_emails.build_router(db=db, get_current_user=get_current_user),
                   admin_routes.build_router(db=db, get_current_user=get_current_user, track=track,
                                             run_seed=run_seed)):
        app.include_router(router, prefix="/api")
    return TestClient(app, raise_server_exceptions=False)


def _user(platform_role: Optional[str], *, barn_admin: bool) -> Dict[str, Any]:
    u = {"id": f"u-{platform_role or 'none'}", "email": f"{platform_role or 'none'}@fixtures.equinesync.invalid",
         "role": "admin" if barn_admin else "horse_owner", "barn_id": "b1",
         "account_status": "active", "role_status": "active"}
    if platform_role:
        u["platform_role"] = platform_role
        u["_privileged_session"] = proven_verdict()
    return u


def _call(client: TestClient, key: str):
    method, path = key.split(" ", 1)
    path = re.sub(r"\{(\w+)\}", lambda m: f"{m.group(1)}-1", path)
    body = {"confirm": "SEED"} if path == "/api/seed" else None
    return client.request(method, path, json=body, headers={"Authorization": "Bearer test"})


def _passes(response) -> bool:
    """Past the gate: anything but a refusal (a missing record, a 500 from the fake database, a success)."""
    return response.status_code not in (401, 403)


def _cases(rows, key, on: bool):
    """(user, should pass) for every platform role, a barn admin with no platform role, and no one."""
    if on:
        run = _pa().AUTHORITY[key].execute
        out = [(_user(r, barn_admin=False), r in run) for r in PLATFORM]
        out.append((_user(None, barn_admin=True), False))  # a barn admin is not a platform role
    else:
        today = _today(rows[key])
        if today["roles"] is None:  # the seed: barn admin, platform role or not
            out = [(_user(r, barn_admin=False), False) for r in PLATFORM]
            out.append((_user(None, barn_admin=True), True))
        else:
            out = [(_user(r, barn_admin=today["barn_admin"]), r in today["roles"]) for r in PLATFORM]
            out.append((_user(None, barn_admin=True), False))
            if today["barn_admin"]:  # the double gate holds: a platform role without the barn role is refused
                out.append((_user("super_admin", barn_admin=False), False))
    out.append((None, False))
    return out


@pytest.mark.parametrize("on", [False, True], ids=["switch_off", "switch_on"])
@pytest.mark.parametrize("key", H1)
def test_each_h1_route_runs_for_exactly_its_roles(rows, monkeypatch, key, on):
    if on:
        monkeypatch.setenv("IDENTITY_FEATURES", SWITCH)
    else:
        monkeypatch.delenv("IDENTITY_FEATURES", raising=False)
    who, seen = _Who(), {"records": [], "denials": []}
    client = _client(monkeypatch, who, seen)
    wrong = []
    for user, should_pass in _cases(rows, key, on):
        who.user = user
        before = len(seen["denials"])
        r = _call(client, key)
        label = (user or {}).get("platform_role") or ("barn admin" if user else "no one")
        if user and user["role"] == "admin" and user.get("platform_role"):
            label += " + barn admin"
        if _passes(r) != should_pass:
            wrong.append((label, should_pass, r.status_code, r.text[:160]))
        elif not should_pass and user is not None and r.status_code == 403 and len(seen["denials"]) == before:
            wrong.append((label, "refused without an audited denial", r.status_code, r.text[:160]))
    assert not wrong, wrong


# ---------------------------------------------------------------- the route lock

# Admin routes the app serves that the matrix has no row for yet (24 Nov 2026, main 25d98de): features added after
# the 22 Oct matrix. Each leaves this list when its row is added. A route that isn't here must have a row.
UNMATRIXED = frozenset({
    "GET /api/admin/break-glass/grants", "POST /api/admin/break-glass/grants",
    "POST /api/admin/break-glass/grants/{grant_id}/close", "POST /api/admin/break-glass/grants/{grant_id}/review",
    "GET /api/admin/identity/duplicate-cases", "GET /api/admin/identity/duplicate-cases/{case_id}",
    "POST /api/admin/identity/duplicate-cases", "POST /api/admin/identity/duplicate-cases/{case_id}/challenge",
    "POST /api/admin/identity/duplicate-cases/{case_id}/decision",
    "POST /api/admin/identity/duplicate-cases/{case_id}/evidence",
    "POST /api/admin/identity/duplicate-cases/{case_id}/withdraw",
    "POST /api/admin/identity/birthdate-corrections/{user_id}",
    "GET /api/admin/provider-credentials", "GET /api/admin/provider-credentials/{credential_id}",
    "GET /api/admin/provider-directory/listings/{listing_id}/reviews", "GET /api/admin/provider-directory/queue",
    "POST /api/admin/provider-directory/listings/{listing_id}/lift",
    "POST /api/admin/provider-directory/listings/{listing_id}/restrict",
    "POST /api/admin/provider-directory/versions/{version_id}/decision",
    "POST /api/admin/provider-dormancy/run", "POST /api/admin/provider-successions/run", "POST /api/admin/referrals/run",
    "GET /api/admin/retention/recovery/proposals", "POST /api/admin/retention/recovery/backups",
    "POST /api/admin/retention/recovery/proposals", "POST /api/admin/retention/recovery/proposals/{proposal_id}/revalidate",
    "POST /api/admin/retention/recovery/{draft_id}/evidence",
    "GET /api/admin/testimonial-consents", "GET /api/admin/testimonial-consents/{consent_id}",
    "GET /api/admin/testimonial-consents/{consent_id}/usable", "POST /api/admin/testimonial-consents",
    "POST /api/admin/testimonial-consents/{consent_id}/revoke", "POST /api/admin/testimonial-consents/{consent_id}/withdraw",
    "GET /api/admin/pilot-close-scorecard",
})


def _platform_route(path: str) -> bool:
    return path.startswith(("/api/admin/", "/api/editor-commands/admin_", "/api/editor-sources/admin_"))


def test_every_platform_route_the_app_serves_has_one_matrix_row_or_is_in_the_known_backlog(rows):
    from server import app

    served = {f"{m} {route.path}" for route in app.routes for m in (getattr(route, "methods", None) or ())
              if m not in ("HEAD", "OPTIONS") and _platform_route(route.path)}
    assert len(UNMATRIXED) == 34
    assert not (UNMATRIXED & set(rows)), sorted(UNMATRIXED & set(rows))  # a route with a row leaves the backlog
    assert UNMATRIXED <= served, sorted(UNMATRIXED - served)  # a route that's gone leaves it too
    without = served - set(rows) - UNMATRIXED
    assert not without, sorted(without)  # a new platform route needs its row
