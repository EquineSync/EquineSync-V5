"""FF-42-R001 H2 (APG-01 P01-H, design note #1673): the 15 rows the matrix's critical-access, editor-alias and
retention-apply groups record, decided by `core/platform_authority.py` behind ``IDENTITY_FEATURES=platform_role_matrix``.

With the switch on, each route runs for exactly the roles the matrix lets run it: the founder alone on the critical
actions and their editor aliases, and on the retention run SA PA for a dry run and SA alone to apply. An alias takes its
roles from its canonical handler's row, so the two can't disagree (F-PM-2). With the switch off, each route runs for
exactly the roles it runs for today. Both halves are checked over HTTP, on real MongoDB, for every platform role, a barn
admin with no platform role, and no one; an allowed caller's action takes effect, and a refused caller's leaves the
target as it was, writes no editor claim and leaves an audited denial."""
from __future__ import annotations

import csv
import importlib
import re
import sys
from pathlib import Path
from typing import Any, Dict, Optional

import httpx
import pytest
from fastapi import FastAPI, HTTPException

BACKEND = Path(__file__).resolve().parents[1]
for p in (BACKEND, BACKEND / "tests"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from privileged_session_support import proven_verdict  # noqa: E402
from test_onboarding_recovery_commands import run_db  # noqa: E402
from test_platform_authority_h1 import H1  # noqa: E402

MATRIX = BACKEND.parent / "docs" / "admin_portal" / "APG-01_PERMISSION_MATRIX_D02_D05.csv"
SWITCH = "platform_role_matrix"
PLATFORM = ("super_admin", "platform_admin", "support_admin", "billing_admin", "read_only_auditor")
CODES = {"SA": "super_admin", "PA": "platform_admin", "SUP": "support_admin",
         "BA": "billing_admin", "AUD": "read_only_auditor"}

# The companion document's three H2 change groups (docs/admin_portal/APG-01_PERMISSION_MATRIX_D02_D05.md).
CRITICAL = (
    "POST /api/admin/portal/users/{user_id}/approve", "POST /api/admin/portal/users/{user_id}/reject",
    "POST /api/admin/portal/users/{user_id}/suspend", "POST /api/admin/portal/users/{user_id}/reactivate",
    "POST /api/admin/portal/facilities/{barn_id}/disable", "POST /api/admin/portal/facilities/{barn_id}/reenable",
    "POST /api/admin/review-queue/{user_id}/approve", "POST /api/admin/review-queue/{user_id}/reject",
)
ALIASES = {  # each editor alias and the canonical handler it runs
    "POST /api/editor-commands/admin_user_action_editor/approve": "POST /api/admin/portal/users/{user_id}/approve",
    "POST /api/editor-commands/admin_user_action_editor/reject": "POST /api/admin/portal/users/{user_id}/reject",
    "POST /api/editor-commands/admin_user_action_editor/suspend": "POST /api/admin/portal/users/{user_id}/suspend",
    "POST /api/editor-commands/admin_user_action_editor/reactivate":
        "POST /api/admin/portal/users/{user_id}/reactivate",
    "POST /api/editor-commands/admin_facility_status_editor/disable":
        "POST /api/admin/portal/facilities/{barn_id}/disable",
    "POST /api/editor-commands/admin_facility_status_editor/reenable":
        "POST /api/admin/portal/facilities/{barn_id}/reenable",
}
RETENTION = ("POST /api/admin/retention/run",)
H2 = CRITICAL + tuple(ALIASES) + RETENTION

# Each case is a route and, for the retention run, which step: its dry run or its apply.
CASES = [(key, None) for key in CRITICAL + tuple(ALIASES)] + [(RETENTION[0], "dry"), (RETENTION[0], "apply")]

# Today's gates, as the code checks them. The users actions pass any platform role at the gate and then allow SA PA;
# the facility actions pass any platform role and then allow the facility writers (SA PA); an alias first passes its
# adapter's roles (``recovery_admin_editors.authorize``) and then runs its canonical handler's checks.
ADAPTER_ROLES = {"admin_user_action_editor": frozenset({"super_admin", "platform_admin", "support_admin"}),
                 "admin_facility_status_editor": frozenset({"super_admin", "platform_admin"})}
TODAY = {
    "users": frozenset({"super_admin", "platform_admin"}),
    "facilities": frozenset({"super_admin", "platform_admin"}),
    "review": frozenset({"super_admin", "platform_admin", "support_admin"}),
    "retention_dry": frozenset(PLATFORM),
    "retention_apply": frozenset({"super_admin", "platform_admin"}),
}


def _pa():
    return importlib.import_module("core.platform_authority")


@pytest.fixture(scope="module")
def rows():
    with MATRIX.open(encoding="utf-8", newline="") as fh:
        return {f"{r['method']} {r['path']}": r for r in csv.DictReader(fh)}


def _kind(key: str) -> str:
    if key in ALIASES:
        return "alias_user" if "admin_user_action_editor" in key else "alias_facility"
    if "/review-queue/" in key:
        return "review"
    if "/portal/users/" in key:
        return "users"
    if "/portal/facilities/" in key:
        return "facilities"
    return "retention"


def _action(key: str) -> str:
    return key.rsplit("/", 1)[1]


def _today(key: str, step: Optional[str]) -> frozenset:
    """Who runs the route today, from the code's own gates (pinned to the matrix below)."""
    kind = _kind(key)
    if kind == "retention":
        return TODAY["retention_" + step]
    if kind.startswith("alias"):
        canonical = _kind(ALIASES[key])
        return ADAPTER_ROLES["admin_user_action_editor" if kind == "alias_user" else "admin_facility_status_editor"] \
            & TODAY[canonical]
    return TODAY[kind]


def _target_roles(key: str, step: Optional[str]) -> frozenset:
    entry = _pa().AUTHORITY[key]
    return frozenset(entry.apply if step == "apply" else entry.execute)


def _codes(text: str) -> frozenset:
    return frozenset(CODES[c] for c in re.findall(r"\b(SA|PA|SUP|BA|AUD)\b", text))


# ---------------------------------------------------------------- the table


def test_h2_enforces_exactly_its_15_rows():
    pa = _pa()
    assert len(H2) == 15 and len(set(H2)) == 15
    assert set(H2) <= set(pa.ENFORCED) and not set(H2) & set(H1)
    assert set(pa.ENFORCED) == set(H1) | set(H2)  # H1 and H2 together, nothing else yet
    # ... and they are the companion document's critical-access, editor-alias and retention-apply groups.
    table = MATRIX.with_suffix(".md").read_text(encoding="utf-8")
    groups = {}
    for line in table.splitlines():
        cells = [c.strip() for c in line.split("|")]
        if len(cells) > 3 and cells[1].startswith(("Critical access changes", "Editor aliases", "Retention apply")):
            groups[cells[1]] = set(re.findall(r"`((?:GET|POST|PUT|PATCH|DELETE) /api/[^`]+)`", cells[-2]))
    assert len(groups) == 3
    assert set().union(*groups.values()) == set(H2)


def test_every_alias_runs_for_exactly_its_canonical_handler_s_roles():
    pa = _pa()
    for alias, canonical in ALIASES.items():
        assert pa.AUTHORITY[alias].execute == pa.AUTHORITY[canonical].execute == frozenset({"super_admin"}), alias


def test_the_retention_run_s_apply_is_narrower_than_its_dry_run():
    pa = _pa()
    assert pa.target(RETENTION[0]) == ("platform_admin", "super_admin")
    assert pa.target(RETENTION[0], step="apply") == ("super_admin",)
    with pytest.raises(KeyError):  # only a route whose row records an apply step has one
        pa.target(CRITICAL[0], step="apply")


def test_roles_follow_the_switch_for_each_step(monkeypatch):
    pa = _pa()
    monkeypatch.delenv("IDENTITY_FEATURES", raising=False)
    assert pa.roles(RETENTION[0], ("super_admin", "platform_admin"), step="apply") == ("super_admin", "platform_admin")
    assert pa.roles(RETENTION[0]) == ()
    monkeypatch.setenv("IDENTITY_FEATURES", SWITCH)
    assert pa.roles(RETENTION[0], ("super_admin", "platform_admin"), step="apply") == ("super_admin",)
    assert pa.roles(RETENTION[0]) == ("platform_admin", "super_admin")


def test_today_s_gates_are_the_roles_the_matrix_records(rows):
    for key, step in CASES:
        current = rows[key]["current_allowed"]
        if _kind(key) == "retention":
            (apply,) = re.match(r"dry: any platform; apply: (.+)$", current).groups()
            assert TODAY["retention_dry"] == frozenset(PLATFORM) and TODAY["retention_apply"] == _codes(apply), key
        elif key in ALIASES:
            # The matrix records the adapter's roles for the alias today (F-PM-2: they disagree with the handler's).
            assert _codes(current.split("(")[0]) == ADAPTER_ROLES[key.split("/")[3]], key
            assert _codes(rows[ALIASES[key]]["current_allowed"].split("(")[0]) == TODAY[_kind(ALIASES[key])], key
        else:
            assert _codes(current.split("(")[0]) == TODAY[_kind(key)], key


# ---------------------------------------------------------------- the routes, over HTTP


class _Who:
    user: Optional[Dict[str, Any]] = None


def _user(platform_role: Optional[str], *, barn_admin: bool, n: int) -> Dict[str, Any]:
    u = {"id": f"caller-{n}", "email": f"caller-{n}@fixtures.equinesync.invalid",
         "role": "admin" if barn_admin else "horse_owner", "barn_id": "home-barn",
         "account_status": "active", "role_status": "active"}
    if platform_role:
        u["platform_role"] = platform_role
        u["_privileged_session"] = proven_verdict()
    return u


def _cases(key: str, step: Optional[str], on: bool):
    """(user, should run) for every platform role, a barn admin with no platform role, and no one."""
    run = _target_roles(key, step) if on else _today(key, step)
    states = (False, True) if on else (False,)
    out = [(platform_role, barn, platform_role in run) for platform_role in PLATFORM for barn in states]
    out.append((None, True, False))  # a barn admin is not a platform role
    out.append(("nobody", False, False))
    return out


def _refusal(key: str, step: Optional[str], on: bool, user: Optional[Dict[str, Any]]):
    """The status and detail the route's gate answers a refused caller with, as its own code words them."""
    if user is None:
        return 401, "Not authenticated"
    role = user.get("platform_role")
    kind = _kind(key)
    if kind == "retention":
        allowed = _target_roles(key, step) if on else _today(key, step)
        if allowed == frozenset(PLATFORM):
            return 403, "Platform admin access required"
        return 403, "Platform role required: " + ", ".join(sorted(allowed))
    if kind.startswith("alias"):
        adapter = ADAPTER_ROLES[key.split("/")[3]]
        if role not in adapter:  # the adapter's own gate, before anything else
            return 403, "Platform role required: " + ", ".join(sorted(adapter))
        # Past the adapter, the command's own checks run before any claim: their refusals come back wrapped.
        if on:
            message = "Platform role required: super_admin"
        else:
            message = f"Your platform role cannot {_action(key)} users."
        return 403, {"code": "editor_command_rejected", "message": message}
    if on:
        return 403, "Platform role required: super_admin"
    if kind == "review":
        return 403, "Platform role required: " + ", ".join(sorted(TODAY["review"]))
    if not role:
        return 403, "Platform admin access required"
    if kind == "users":
        return 403, f"Your platform role cannot {_action(key)} users."
    return 403, "Insufficient platform role."


async def _seed_target(db, key: str, n: int) -> Optional[Dict[str, Any]]:
    """A fresh target the action can act on, as (collection, id)."""
    action = _action(key)
    kind = _kind(ALIASES.get(key, key))
    if kind in ("users", "review"):
        status = {"approve": "pending", "reject": "pending", "suspend": "active", "reactivate": "suspended"}[action]
        doc = {"id": f"target-{n}", "email": f"target-{n}@fixtures.equinesync.invalid", "role": "trainer",
               "barn_id": "home-barn", "role_status": "pending_review" if kind == "review" else
               ("pending" if action in ("approve", "reject") else "active"),
               "account_status": status if action in ("suspend", "reactivate") else "active"}
        await db.users.insert_one(dict(doc))
        return {"collection": "users", "id": doc["id"]}
    if kind == "facilities":
        doc = {"id": f"barn-{n}", "name": f"Barn {n}", "status": "active" if action == "disable" else "disabled"}
        await db.barns.insert_one(dict(doc))
        return {"collection": "barns", "id": doc["id"]}
    return None


def _effect(key: str, before: Dict[str, Any], after: Dict[str, Any]) -> bool:
    action = _action(key)
    kind = _kind(ALIASES.get(key, key))
    if kind == "review":
        return after["role_status"] == ("approved" if action == "approve" else "rejected")
    if kind == "users":
        field, value = {"approve": ("role_status", "active"), "reject": ("role_status", "rejected"),
                        "suspend": ("account_status", "suspended"),
                        "reactivate": ("account_status", "active")}[action]
        return after[field] == value and before[field] != value
    return after["status"] == ("disabled" if action == "disable" else "active")


def _app(db, who: _Who):
    from routes import admin_review, retention
    from routes.admin_portal import build_router as portal_router

    async def current():
        if who.user is None:
            raise HTTPException(401, "Not authenticated")
        return dict(who.user)

    app = FastAPI()
    for router in (portal_router(db=db, get_current_user=current),
                   admin_review.build_router(db=db, get_current_user=current),
                   retention.build_router(db=db, get_current_user=current)):
        app.include_router(router, prefix="/api")
    return app


async def _call(c, db, key: str, step: Optional[str], target: Optional[Dict[str, Any]], n: int):
    from core.editor_commands import version
    from routes.admin_portal._helpers import _FACILITY_DISABLE_REASON_CATEGORIES

    method, path = key.split(" ", 1)
    reason = sorted(_FACILITY_DISABLE_REASON_CATEGORIES)[0]
    if _kind(key) == "retention":
        return await c.post(path, json={"apply": step == "apply"})
    if key in ALIASES:
        row = await db[target["collection"]].find_one({"id": target["id"]})
        data = {"reason_category": reason} if _action(key) == "disable" else {}
        body = {"request_id": f"h2-request-{n}", "base_version": version(row), "data": data,
                "context": {"subject_id": target["id"], "record_id": _action(key),
                            "source_version": "everyday-editor:v1"}}
        return await c.post(path, json=body)
    path = re.sub(r"\{(\w+)\}", target["id"], path)
    body = {"reason_category": reason} if _action(key) == "disable" and "/facilities/" in key else {}
    return await c.request(method, path, json=body)


def _patch_audit(monkeypatch, seen):
    async def record(**kwargs):
        seen["records"].append(kwargs)

    async def record_required(**kwargs):
        seen["records"].append(kwargs)
        return {"id": f"audit-{len(seen['records'])}", **kwargs}

    def record_denial(*args, **kwargs):
        seen["denials"].append((args, kwargs))

    async def record_denial_awaited(*args, **kwargs):
        seen["denials"].append((args, kwargs))

    monkeypatch.setattr("core.audit.record", record)
    monkeypatch.setattr("core.audit.record_required", record_required)
    monkeypatch.setattr("core.audit.record_denial", record_denial)
    monkeypatch.setattr("core.audit.record_denial_awaited", record_denial_awaited)


@pytest.mark.requires_mongo
@pytest.mark.parametrize("on", [False, True], ids=["switch_off", "switch_on"])
@pytest.mark.parametrize("key, step", CASES, ids=[k + (f" ({s})" if s else "") for k, s in CASES])
def test_each_h2_route_runs_for_exactly_its_roles(_require_mongo, monkeypatch, key, step, on):
    """Each caller the route should serve gets the action done; each other is refused by its gate, with the gate's
    own status and words, the target as it was, no editor claim written, and an audited denial for every 403."""
    from core import retention as retention_core
    from core.editor_commands import COLLECTION

    if on:
        monkeypatch.setenv("IDENTITY_FEATURES", SWITCH)
    else:
        monkeypatch.delenv("IDENTITY_FEATURES", raising=False)
    seen = {"records": [], "denials": [], "runs": []}
    _patch_audit(monkeypatch, seen)

    async def run_retention_job(db, *, apply, trigger, actor, limit):
        seen["runs"].append(apply)
        return {"id": f"run-{len(seen['runs'])}", "apply": apply}

    monkeypatch.setattr(retention_core, "run_retention_job", run_retention_job)
    wrong = []

    async def check(db):
        who = _Who()
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=_app(db, who)), base_url="http://test") as c:
            for n, (platform_role, barn_admin, should_run) in enumerate(_cases(key, step, on)):
                if platform_role == "nobody":
                    user = None
                else:
                    user = _user(platform_role, barn_admin=barn_admin, n=n)
                    await db.users.insert_one(dict(user))
                who.user = user
                target = await _seed_target(db, key, n)
                before = await db[target["collection"]].find_one({"id": target["id"]}, {"_id": 0}) if target else None
                claims = await db[COLLECTION].count_documents({})
                runs, denials = len(seen["runs"]), len(seen["denials"])
                r = await _call(c, db, key, step, target, n)
                after = await db[target["collection"]].find_one({"id": target["id"]}, {"_id": 0}) if target else None
                label = {"nobody": "no one", None: "barn admin"}.get(platform_role, platform_role) + (
                    " + barn admin" if barn_admin and platform_role else "")
                if should_run:
                    ran = r.status_code == 200 and (
                        seen["runs"][runs:] == [step == "apply"] if _kind(key) == "retention" else _effect(key, before, after))
                    if not ran:
                        wrong.append((label, "should run", r.status_code, r.text[:200]))
                    continue
                want = _refusal(key, step, on, user)
                got = (r.status_code, r.json().get("detail") if r.headers.get("content-type", "").startswith(
                    "application/json") else None)
                if got != want:
                    wrong.append((label, "refused as", want, "got", got))
                elif after != before or len(seen["runs"]) != runs:
                    wrong.append((label, "refused, but the action took effect"))
                elif await db[COLLECTION].count_documents({}) != claims:
                    wrong.append((label, "refused, but an editor claim was written"))
                elif r.status_code == 403 and len(seen["denials"]) == denials:
                    wrong.append((label, "refused without an audited denial", got))

    run_db(check)
    assert not wrong, wrong
