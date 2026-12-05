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
from test_owner_sees_everything import _RichCursor, _RichDB  # noqa: E402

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
    assert set(pa.H1) == set(H1) and set(H1) <= set(pa.ENFORCED)  # H3's test holds ENFORCED to H1, H2 and H3 together
    assert set(H1) <= set(pa.AUTHORITY)
    # ... and they are the companion document's first three change groups, route for route.
    table = (MATRIX.with_suffix(".md")).read_text(encoding="utf-8")
    groups = {}
    for line in table.splitlines():
        cells = [c.strip() for c in line.split("|")]
        if len(cells) > 3 and cells[1].startswith(("Section reads", "Reads the auditor gains", "The barn-role double gate")):
            groups[cells[1]] = set(re.findall(r"`((?:GET|POST|PUT|PATCH|DELETE) /api/[^`]+)`", cells[-2]))
    assert len(groups) == 3
    assert set().union(*groups.values()) == set(H1)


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
    with pytest.raises(KeyError):  # a route the switch doesn't decide can't ask for the matrix's roles
        pa.roles("POST /api/notifications/drain")


# ---------------------------------------------------------------- over HTTP

# The roles each route's own gate passes today (25d98de), by the gate it calls. Held to the matrix's
# `current_allowed` by test_today_s_gates_are_the_roles_the_matrix_records.
PORTAL_GATE = ()  # require_platform_role(user): any platform role
BILLING_GATE = ("super_admin", "platform_admin", "billing_admin")  # _require_platform_billing_authority
LEGACY_GATE = ("super_admin", "platform_admin", "billing_admin", "support_admin", "read_only_auditor")
EMAIL_PASS_GATE = ("super_admin", "platform_admin", "billing_admin")


def _gate(key: str):
    """(kind, the role set today's gate passes) for a route."""
    if key in AUDITOR_READS:
        return "billing", BILLING_GATE
    if key == "POST /api/seed":
        return "seed", None
    if key == "POST /api/admin/subscriptions/email-pass":
        return "platform", EMAIL_PASS_GATE
    if key in DOUBLE_GATE:
        return "platform", LEGACY_GATE
    return "platform", PORTAL_GATE


def test_today_s_gates_are_the_roles_the_matrix_records(rows):
    for key in H1:
        kind, today = _gate(key)
        recorded = _today(rows[key])
        if kind == "seed":
            assert recorded["roles"] is None and recorded["barn_admin"], key
            continue
        assert (frozenset(today) or frozenset(PLATFORM)) == recorded["roles"], key
        assert recorded["barn_admin"] == (key in DOUBLE_GATE), key


def _refusal(key: str, on: bool, user: Optional[Dict[str, Any]]):
    """The status and detail the route's gate answers a refused caller with, as its own code words them."""
    kind, today = _gate(key)
    if user is None and kind != "seed":
        return 401, "Not authenticated"
    if kind == "seed":
        return 403, "Super admin access required" if on else "Admin access required"
    if not on and key in DOUBLE_GATE and user["role"] != "admin":
        return 403, "Admin only"  # the barn-role gate, before the route's own
    roles = tuple(sorted(_pa().AUTHORITY[key].execute)) if on else today
    if kind == "billing":
        return 403, f"Platform billing authority required ({', '.join(roles)})."
    if not roles:
        return 403, "Platform admin access required"
    return 403, "Platform role required: " + ", ".join(sorted(set(roles)))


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

    async def record_required(**kwargs):
        seen["records"].append(kwargs)
        return {"id": "audit-1", **kwargs}

    def record_denial(*args, **kwargs):
        seen["denials"].append((args, kwargs))

    async def record_denial_awaited(*args, **kwargs):
        seen["denials"].append((args, kwargs))

    def skip(cursor, n):  # the fake database's cursor has no skip; the list reads page with it
        cursor.rows = cursor.rows[n:]
        return cursor

    assert "skip" not in vars(_RichCursor), "the fake cursor has its own skip now: drop this one"

    monkeypatch.setattr("core.audit.record", record)
    monkeypatch.setattr("core.audit.record_required", record_required)
    monkeypatch.setattr("core.audit.record_denial", record_denial)
    monkeypatch.setattr("core.audit.record_denial_awaited", record_denial_awaited)
    monkeypatch.setattr(_RichCursor, "skip", skip, raising=False)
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
    client = TestClient(app, raise_server_exceptions=False)
    client.db = db
    return client


def _user(platform_role: Optional[str], *, barn_admin: bool) -> Dict[str, Any]:
    u = {"id": f"u-{platform_role or 'none'}", "email": f"{platform_role or 'none'}@fixtures.equinesync.invalid",
         "role": "admin" if barn_admin else "horse_owner", "barn_id": "b1",
         "account_status": "active", "role_status": "active"}
    if platform_role:
        u["platform_role"] = platform_role
        u["_privileged_session"] = proven_verdict()
    return u


def _call(client: TestClient, key: str, *, body: Any = "default", auth: bool = True):
    method, path = key.split(" ", 1)
    path = re.sub(r"\{(\w+)\}", lambda m: f"{m.group(1)}-1", path)
    if body == "default":
        body = {"confirm": "SEED"} if path == "/api/seed" else None
    return client.request(method, path, json=body, headers={"Authorization": "Bearer test"} if auth else {})


def _detail(response):
    try:
        return response.json().get("detail")
    except ValueError:
        return None


GATE_WORDS = ("Platform role required: ", "Platform admin access required", "Platform billing authority required",
              "Admin only", "Admin access required", "Super admin access required", "Not authenticated")


def _ran(key: str, response, founder) -> bool:
    """The route ran for this caller. A route without an id answers 200. A route with one finds nothing at the made-up
    id, so it answers 404, with the same words it gives the founder, and those words aren't a gate's. A refusal or a
    server error is not a run."""
    if key == "POST /api/seed":
        # P01-E2 (R-487-D06): a caller past every gate reaches the route's own refusal of the reset
        # (409 starter_reset_unavailable), never a gate's answer; that is the seed having run.
        detail = _detail(response)
        return response.status_code == 409 and isinstance(detail, dict) and detail.get("code") == "starter_reset_unavailable"
    if "{" not in key:
        return response.status_code == 200
    detail = _detail(response)
    return (response.status_code == 404 and detail is not None and detail == founder
            and not (isinstance(detail, str) and detail.startswith(GATE_WORDS)))


def _cases(rows, key, on: bool):
    """(user, should run) for every platform role, a barn admin with no platform role, and no one. With the switch on,
    each platform role is also called holding the barn role admin, which must not change the matrix's answer."""
    if on:
        run = _pa().AUTHORITY[key].execute
        out = [(_user(r, barn_admin=b), r in run) for r in PLATFORM for b in (False, True)]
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
    """Each caller the route should serve gets an answer; each other is refused by its gate, with the gate's own
    status and words, and every 403 leaves an audited denial."""
    if on:
        monkeypatch.setenv("IDENTITY_FEATURES", SWITCH)
    else:
        monkeypatch.delenv("IDENTITY_FEATURES", raising=False)
    who, seen = _Who(), {"records": [], "denials": []}
    client = _client(monkeypatch, who, seen)
    today = _today(rows[key])
    who.user = _user("super_admin", barn_admin=bool(today["barn_admin"]) and not on)
    founder = _detail(_call(client, key))  # what the founder is told at the made-up id (every H1 route serves them)
    wrong = []
    for user, should_run in _cases(rows, key, on):
        who.user = user
        before = len(seen["denials"])
        r = _call(client, key)
        label = (user or {}).get("platform_role") or ("barn admin" if user else "no one")
        if user and user["role"] == "admin" and user.get("platform_role"):
            label += " + barn admin"
        if should_run:
            if not _ran(key, r, founder):
                wrong.append((label, "should run", r.status_code, r.text[:160]))
            continue
        want = _refusal(key, on, user)
        got = (r.status_code, (r.json() if r.headers.get("content-type", "").startswith("application/json")
                               else {}).get("detail"))
        if got != want:
            wrong.append((label, "refused as", want, "got", got))
        elif r.status_code == 403 and len(seen["denials"]) == before:
            wrong.append((label, "refused without an audited denial", got))
    assert not wrong, wrong


def test_with_the_switch_on_the_seed_still_refuses_in_production_without_its_flag_or_confirm(monkeypatch):
    from routes import admin as admin_routes

    monkeypatch.setenv("IDENTITY_FEATURES", SWITCH)
    who, seen = _Who(), {"records": [], "denials": []}
    client = _client(monkeypatch, who, seen)
    who.user = _user("super_admin", barn_admin=False)
    # the founder, with everything in order, passes every gate and reaches the reset's refusal (P01-E2, R-487-D06)
    ok = _call(client, "POST /api/seed")
    assert ok.status_code == 409 and ok.json()["detail"]["code"] == "starter_reset_unavailable"

    assert _call(client, "POST /api/seed", body={}).status_code == 400  # no confirmation token
    assert _call(client, "POST /api/seed", auth=False).status_code == 401  # not signed in
    monkeypatch.setenv("ALLOW_SEED_ROUTE", "false")
    assert _call(client, "POST /api/seed").status_code == 404  # the route's flag is off
    monkeypatch.setenv("ALLOW_SEED_ROUTE", "true")
    monkeypatch.setattr(admin_routes, "is_production", lambda: True)
    assert _call(client, "POST /api/seed").status_code == 404  # production, whoever asks


def test_with_the_switch_on_the_seed_s_audit_row_names_the_platform_role_that_decided(monkeypatch):
    monkeypatch.setenv("IDENTITY_FEATURES", SWITCH)
    who, seen = _Who(), {"records": [], "denials": []}
    client = _client(monkeypatch, who, seen)
    for platform_role in ("super_admin", "platform_admin"):
        who.user = _user(platform_role, barn_admin=False)
        _call(client, "POST /api/seed")
    attempts = [r for r in seen["records"] if r.get("action") == "admin.seed.attempt"]
    # P01-E2 (R-487-D06): the founder passes the gate and the reset itself is refused (409); the
    # platform admin is refused by the gate (403). Each row names the platform role that decided.
    assert [(a["outcome"], a["metadata"].get("platform_role"), a["metadata"].get("code")) for a in attempts] == [
        ("denied", "super_admin", 409), ("denied", "platform_admin", 403)]


@pytest.mark.parametrize("on, platform_role, writes", [
    (True, "read_only_auditor", False), (True, "billing_admin", True), (True, "super_admin", True),
    (True, "platform_admin", True), (False, "billing_admin", True), (False, "platform_admin", True),
], ids=["switch_on-auditor", "switch_on-billing_admin", "switch_on-founder", "switch_on-platform_admin",
        "switch_off-billing_admin", "switch_off-platform_admin"])
def test_a_receipt_read_shows_its_audit_repair_and_only_a_billing_role_s_read_writes_it(monkeypatch, on, platform_role,
                                                                                        writes):
    """The receipt read repairs a summary whose audit verification was unknown, once the audit store finds the outcome
    row. An auditor mutates nothing (FD-2026-09-25-35) and reaches this read only with the switch on, so it is shown the
    repair and the stored row stays as it was (CodeRabbit on #1709). The billing roles that read it today still write
    it, with the switch on or off."""
    if on:
        monkeypatch.setenv("IDENTITY_FEATURES", SWITCH)
    else:
        monkeypatch.delenv("IDENTITY_FEATURES", raising=False)
    who, seen = _Who(), {"records": [], "denials": []}
    client = _client(monkeypatch, who, seen)

    async def found(action_id, _db=None):
        return {"audit_action_id": action_id, "audit_outcome": "success", "audit_outcome_recorded": True}

    monkeypatch.setattr("core.audit.outcome_status", found)
    unknown = {field: {"audit_action_id": f"act-{field}-1", "audit_outcome_recorded": None}
               for field in ("audit", "reconcile_audit")}
    client.db["admin_operations"].rows.append({"_id": "op-receipt-0001", "action": "admin.billing.credit",
                                               "state": "succeeded", "lease_version": 3,
                                               **{field: dict(row) for field, row in unknown.items()}})
    who.user = _user(platform_role, barn_admin=False)
    r = client.get("/api/admin/billing/operations/op-receipt-0001", headers={"Authorization": "Bearer test"})
    assert r.status_code == 200, r.text
    repaired = {field: {**row, "audit_outcome": "success", "audit_outcome_recorded": True}
                for field, row in unknown.items()}
    for field in unknown:  # the caller is shown what the audit store confirmed, whether or not it is written
        assert r.json()[field] == repaired[field], field
    stored = client.db["admin_operations"].rows[0]
    assert {field: stored[field] for field in unknown} == (repaired if writes else unknown)
    assert client.db.written == ({"admin_operations"} if writes else set())  # nor to any other collection this read uses


# ---------------------------------------------------------------- the route lock

# Admin routes the app serves that the matrix has no row for yet (24 Nov 2026, main 25d98de): features added after
# the 22 Oct matrix. Each leaves this list when its row is added. A route that isn't here must have a row. The
# credential reopen (super admin only) came with #1706 after the list was made and was the 35th until #1711 gave it
# its row.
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

    with MATRIX.open(encoding="utf-8", newline="") as fh:
        keys = [f"{r['method']} {r['path']}" for r in csv.DictReader(fh)]
    assert len(keys) == len(set(keys)), sorted({k for k in keys if keys.count(k) > 1})  # one row each
    served = {f"{m} {route.path}" for route in app.routes for m in (getattr(route, "methods", None) or ())
              if m not in ("HEAD", "OPTIONS") and _platform_route(route.path)}
    assert len(UNMATRIXED) == 34
    assert not (UNMATRIXED & set(rows)), sorted(UNMATRIXED & set(rows))  # a route with a row leaves the backlog
    assert UNMATRIXED <= served, sorted(UNMATRIXED - served)  # a route that's gone leaves it too
    without = served - set(rows) - UNMATRIXED
    assert not without, sorted(without)  # a new platform route needs its row
