"""FD-2026-09-20-28: platform roles are EquineSync-personnel only.

PA-02: no sign-up, invite, onboarding, intake, admin-portal or support route
sets, accepts or copies ``platform_role``; the only path is
scripts/bootstrap_platform_admin.py with its audit entry.
PA-03: a barn ``admin`` never inherits a platform role; the portal refuses
them with an audit denial.
PA-04: the holders page is readable by ``super_admin`` only.
PA-06 / PA-07: the lexicon holds in code, copy and the pilot record.
"""
from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List

from fastapi import FastAPI
from fastapi.testclient import TestClient
from privileged_session_support import proven_verdict  # noqa: E402  (P01-D: the verdict the auth layer attaches)

os.environ.setdefault("MONGO_URL", "mongodb" + "://127.0.0.1:27017/?serverSelectionTimeoutMS=3000")
os.environ.setdefault("DB_NAME", "test_database")
BACKEND = Path(__file__).resolve().parents[1]
ROOT = BACKEND.parent
for p in (BACKEND, BACKEND / "tests"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from _signup_fixtures import signup_fields  # noqa: E402
from test_minor_account_policy import _auth_client  # noqa: E402
from test_provider_kyc_eligibility import _DB  # noqa: E402
from core.constants import ROLE_LABELS  # noqa: E402
from core.permissions import PLATFORM_ROLES  # noqa: E402
from routes.admin_portal._helpers import SECTION_CAPABILITIES  # noqa: E402
from routes.admin_portal.portal import build_router as build_portal_router  # noqa: E402

ROUTE_FILES = [
    "auth.py", "invites.py", "onboarding.py", "student_guardians.py",
    "barn_owner_intake.py", "guardian_intake.py", "manager_intake.py", "owner_intake.py", "staff_intake.py",
    "trainer_intake.py", "admin_portal/users.py", "admin_portal/support.py",
]
WRITE_MARKERS = ("$set", "$unset", "insert_one", "update_one", "replace_one", "insert_many", "update_many")


def _portal_client(db: _DB, user: Dict[str, Any]) -> TestClient:
    async def get_current_user():
        return dict(user)
    app = FastAPI()
    app.include_router(build_portal_router(db=db, get_current_user=get_current_user), prefix="/api")
    return TestClient(app)


def _capture_audit(monkeypatch) -> Dict[str, List[Any]]:
    seen: Dict[str, List[Any]] = {"records": [], "denials": []}

    async def record(**kwargs):
        seen["records"].append(kwargs)

    def record_denial(*args, **kwargs):
        seen["denials"].append((args, kwargs))

    monkeypatch.setattr("core.audit.record", record)
    monkeypatch.setattr("core.audit.record_denial", record_denial)
    return seen


# ---------------------------------------------------------------- PA-AT-01

def test_public_sign_up_ignores_a_platform_role_in_the_request():
    client, db = _auth_client()
    r = client.post("/api/auth/signup", json={
        "email": "owner@example.com", "password": "longenough1", "full_name": "O", "role": "horse_owner",
        **signup_fields("horse_owner"), "platform_role": "super_admin", "_privileged_session": proven_verdict(),
    })
    assert r.status_code == 200, r.text
    r2 = client.post("/api/auth/register", json={
        "email": "reg@example.com", "password": "longenough1", "full_name": "R", "role": "admin",
        "platform_role": "platform_admin", "_privileged_session": proven_verdict(),
    })
    assert r2.status_code == 200, r2.text
    assert len(db.users.rows) == 2
    for row in db.users.rows:
        assert "platform_role" not in row, row
    assert "platform_role" not in r.text and "platform_role" not in r2.text


# ---------------------------------------------------------------- PA-02 / PA-AT-03 (source)

def test_no_route_sets_accepts_or_copies_platform_role():
    offenders = []
    for path in sorted((BACKEND / "routes").rglob("*.py")):
        rel = path.relative_to(BACKEND).as_posix()
        for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if "platform_role" not in line:
                continue
            if re.match(r"\s*platform_role\s*:\s*(Optional|str|Any)", line):
                offenders.append(f"{rel}:{n} pydantic field: {line.strip()}")
            if any(marker in line for marker in WRITE_MARKERS):
                offenders.append(f"{rel}:{n} write: {line.strip()}")
            m = re.search(r"(\w+)\[\"platform_role\"\]\s*=", line)
            if m and m.group(1) not in {"mongo_q", "query", "q", "filters", "where"}:
                offenders.append(f"{rel}:{n} assignment: {line.strip()}")
            if re.search(r"platform_role.*\b(body|payload)\.", line) or re.search(r"\b(body|payload)\.platform_role", line):
                offenders.append(f"{rel}:{n} request copy: {line.strip()}")
    assert offenders == [], "\n".join(offenders)
    for name in ROUTE_FILES:
        assert (BACKEND / "routes" / name).exists(), name
    # the one assignment path, with its audit entry and a demotion branch
    script = (BACKEND / "scripts" / "bootstrap_platform_admin.py").read_text(encoding="utf-8")
    assert 'update_doc["platform_role"] = target_role' in script
    assert '"$unset": {"platform_role": ""}' in script
    assert '"action": "admin.platform_role.bootstrap"' in script
    # The UAT seed scripts also write a platform role for the seeded roster;
    # they refuse APP_ENV=production unless --allow-prod is passed, which is
    # the founder's explicit act. Nothing else in the backend assigns one.
    seeds = {"backend/scripts/seed_bn12_uat_accounts.py", "backend/scripts/seed_bn13_role_smoke_accounts.py"}
    for rel in seeds:
        assert "APP_ENV is production" in (ROOT / rel).read_text(encoding="utf-8"), rel
    others = []
    for p in BACKEND.rglob("*.py"):
        if "tests" in p.parts or "__pycache__" in p.parts or p.name == "bootstrap_platform_admin.py":
            continue
        rel = p.relative_to(ROOT).as_posix()
        if rel in seeds:
            continue
        for line in p.read_text(encoding="utf-8").splitlines():
            if re.search(r'\["platform_role"\]\s*=', line) and "mongo_q[" not in line:
                others.append(f"{rel}: {line.strip()}")
    assert others == [], others


# ---------------------------------------------------------------- PA-AT-04 (invalid value refused before any connection)

def test_bootstrap_script_refuses_an_unknown_role_before_touching_the_database():
    env = {**os.environ, "MONGO_URL": "mongodb" + "://127.0.0.1:1/?serverSelectionTimeoutMS=200", "DB_NAME": "never"}
    proc = subprocess.run([sys.executable, str(BACKEND / "scripts" / "bootstrap_platform_admin.py"),
                           "--email", "nobody@example.com", "--platform-role", "barn_admin"],
                          capture_output=True, text=True, env=env, timeout=60, cwd=str(ROOT))
    assert proc.returncode == 2, (proc.returncode, proc.stderr)
    assert "unknown platform role" in proc.stderr
    assert "none" in proc.stderr and "super_admin" in proc.stderr


# ---------------------------------------------------------------- PA-AT-02 / PA-03

def test_a_barn_admin_without_a_platform_role_is_refused_by_the_portal_with_an_audit_denial(monkeypatch):
    seen = _capture_audit(monkeypatch)
    db = _DB()
    db.users.rows.append({"id": "ba-1", "email": "ba@x.test", "role": "admin", "barn_id": "barn-1"})
    client = _portal_client(db, {"id": "ba-1", "email": "ba@x.test", "role": "admin", "barn_id": "barn-1"})
    for path in ("/api/admin/portal/platform-roles", "/api/admin/portal/users", "/api/admin/portal/me"):
        r = client.get(path)
        assert r.status_code == 403, (path, r.text)
        assert "items" not in r.text and "ba@x.test" not in r.text
    assert len(seen["denials"]) >= 3
    assert all(args[1] == "admin:portal_access" for args, _ in seen["denials"])


# ---------------------------------------------------------------- PA-04 / PA-AT-05

def _seed_holders(db: _DB):
    db.users.rows += [
        {"id": "founder", "email": "founder@equine-sync.com", "full_name": "Founder", "platform_role": "super_admin", "_privileged_session": proven_verdict(),
         "platform_role_updated_at": "2026-09-18T07:00:00+00:00", "role": "admin", "barn_id": "primary",
         "password_hash": "x"},
        {"id": "emp-1", "email": "support@equine-sync.com", "full_name": "Emp", "platform_role": "support_admin", "_privileged_session": proven_verdict(),
         "role": "horse_owner", "barn_id": "primary", "password_hash": "y"},
        {"id": "ba-2", "email": "client@barn.test", "full_name": "Client", "role": "admin", "barn_id": "barn-1"},
        {"id": "old", "email": "former@equine-sync.com", "role": "rider", "platform_role": None},
    ]
    db.audit_log.rows.append({"ts": "2026-09-18T07:00:00+00:00", "action": "admin.platform_role.bootstrap",
                              "actor_email": "(cli)", "resource_id": "founder",
                              "metadata": {"previous_platform_role": "(none)", "new_platform_role": "super_admin"}})
    return db


def test_the_holders_page_lists_platform_roles_for_super_admin_and_the_auditor(monkeypatch):
    seen = _capture_audit(monkeypatch)
    db = _seed_holders(_DB())
    r = _portal_client(db, db.users.rows[0]).get("/api/admin/portal/platform-roles")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["count"] == 2 and body["policy"] == "FD-2026-09-20-28"
    assert [i["email"] for i in body["items"]] == ["founder@equine-sync.com", "support@equine-sync.com"]
    founder = body["items"][0]
    assert founder["platform_role"] == "super_admin" and founder["set_by"] == "(cli)"
    assert founder["set_at"] == "2026-09-18T07:00:00+00:00" and founder["set_from"] == "(none)"
    assert body["items"][1]["set_by"] == "(not recorded)"
    assert "client@barn.test" not in r.text and "password" not in r.text.lower()
    assert body["assignment_path"] == "scripts/bootstrap_platform_admin.py"
    assert any(rec["action"] == "admin.platform_roles.listed" for rec in seen["records"])
    # F-24-1: the auditor reads it too (attestation reads); every other role is refused
    r_aud = _portal_client(db, {**db.users.rows[1], "platform_role": "read_only_auditor", "_privileged_session": proven_verdict()}).get("/api/admin/portal/platform-roles")
    assert r_aud.status_code == 200 and r_aud.json()["count"] == 2
    for role in sorted(PLATFORM_ROLES - {"super_admin", "read_only_auditor"}):
        r2 = _portal_client(db, {**db.users.rows[1], "platform_role": role}).get("/api/admin/portal/platform-roles")
        assert r2.status_code == 403, (role, r2.text)


def test_section_maps_and_sidebar_carry_the_page_for_super_admin_and_the_auditor():
    assert SECTION_CAPABILITIES["platform_roles"] == ["super_admin", "read_only_auditor"]
    assert "read_only_auditor" in SECTION_CAPABILITIES["users"]
    perms = (ROOT / "frontend" / "src" / "lib" / "permissions.js").read_text(encoding="utf-8")
    assert 'platform_roles: ["super_admin", "read_only_auditor"]' in perms
    sidebar = (ROOT / "frontend" / "src" / "pages" / "admin" / "AdminSidebar.jsx").read_text(encoding="utf-8")
    assert 'key: "platform_roles"' in sidebar and '"/admin/portal/platform-roles"' in sidebar
    app = (ROOT / "frontend" / "src" / "App.js").read_text(encoding="utf-8")
    assert '<Route path="platform-roles" element={<AdminPlatformRoles />} />' in app


# ---------------------------------------------------------------- PA-06 / PA-07 / PA-AT-06

LEXICON_ALLOWED = {
    "docs/EQUINESYNC_ADMIN.md", "docs/FOUNDER_DECISIONS_2026-09-09.md", "docs/FOUNDER_DECISIONS_2026-09-20.md",
    "docs/FOUNDER_DIRECTIVE_QUEUE.md", "docs/founder_directives/FD-2026-09-20-28_PLATFORM_ADMIN_TERMINOLOGY.md",
    "backend/tests/test_platform_role_isolation.py",
}


def test_program_admin_is_retired_and_clients_never_see_a_bare_admin():
    hits = set()
    for root in (ROOT / "backend", ROOT / "docs", ROOT / "frontend" / "src"):
        for path in root.rglob("*"):
            if not path.is_file() or "node_modules" in path.parts or "__pycache__" in path.parts:
                continue
            if path.suffix not in {".py", ".md", ".js", ".jsx", ".json", ".txt"}:
                continue
            try:
                text = path.read_text(encoding="utf-8")
            except (UnicodeDecodeError, OSError):
                continue
            if "program admin" in text.lower():
                hits.add(path.relative_to(ROOT).as_posix())
    assert hits <= LEXICON_ALLOWED, sorted(hits - LEXICON_ALLOWED)
    from core.rf19_staging_uat_evidence_capture import PILOT_COHORT
    lvm = next(c for c in PILOT_COHORT if c["facility"] == "LVM Riding")
    assert lvm["roles"][0] == "Program Director (Barn Admin role)"
    assert ROLE_LABELS["admin"].startswith("Barn Admin")
    auth = (BACKEND / "routes" / "auth.py").read_text(encoding="utf-8")
    assert "_role_labels.get(role" in auth  # the welcome email no longer says "Admin" to a client
    staff = (ROOT / "frontend" / "src" / "components" / "onboarding" / "StaffStep.jsx").read_text(encoding="utf-8")
    assert 'l: "Barn Admin"' in staff
    lexicon = (ROOT / "docs" / "EQUINESYNC_ADMIN.md").read_text(encoding="utf-8")
    assert "Program Director" in lexicon and "FD-2026-09-20-28" in lexicon


def test_user_detail_counts_every_horse_a_person_owns(monkeypatch):
    # Founder C91: a co-owner's horses are theirs in the portal's count too.
    # D-08a: the user detail is a fail-closed read, so the fake app gets an acknowledging audit store.
    from audit_test_support import fake_audit_store
    fake_audit_store(monkeypatch)
    db = _DB()
    _seed_holders(db)
    db.horses.rows += [{"id": "h-1", "name": "Named", "owner_id": "ba-2"},
                       {"id": "h-2", "name": "Linked", "owner_id": "first", "owner_user_id": "ba-2"},
                       {"id": "h-3", "name": "Shared", "owner_id": "first", "secondary_owner_ids": ["ba-2"]},
                       {"id": "h-4", "name": "Trained", "owner_id": "first", "trainer_id": "ba-2"}]
    founder = next(u for u in db.users.rows if u["id"] == "founder")
    r = _portal_client(db, founder).get("/api/admin/portal/users/ba-2")
    assert r.status_code == 200, r.text
    assert r.json()["horses"]["count"] == 3
