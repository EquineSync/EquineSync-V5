"""P01-E2 (ADM-005 part 2, D-08a): the Founder-approved audit classes, as far as they are implemented.

The Founder classified 77 routes on 18 Oct 2026 (decisions/founder_decisions_2026-10-18/
audit_route_classifications_approved.csv). This file holds core/audit_policy.py to that table
for the classes implemented so far: the 19 portal reads that return per-customer rows or the
audit trail. AE-1 checks the policy module against the table. AE-2 and AE-3 exercise those
reads through the real application on the local database: an access row is acknowledged before
anything is disclosed, and a store that does not acknowledge turns the read into a 503. AE-4
reaches the route class's fail-open branch with a test-only routine read, since no production
route is in that set yet.
"""
from __future__ import annotations

import csv
import re
import sys
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[2]
BACKEND = ROOT / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))
if str(Path(__file__).resolve().parent) not in sys.path:
    sys.path.insert(0, str(Path(__file__).resolve().parent))

from core import audit  # noqa: E402
from core import audit_policy as ap  # noqa: E402
from core.audit_route import ACCESS_ACTION  # noqa: E402
from audit_test_support import fake_audit_store  # noqa: E402
from privileged_session_support import establish_privileged_session  # noqa: E402

TABLE = ROOT / "docs" / "admin_portal" / "decisions" / "founder_decisions_2026-10-18" / "audit_route_classifications_approved.csv"
PORTAL = "/api/admin/portal/"


def _table():
    with TABLE.open(encoding="utf-8-sig", newline="") as fh:
        return {(r["method"], r["path"]): r for r in csv.DictReader(fh)}


# ---------------------------------------------------------------------------
# AE-1: the policy module against the approved table.

def test_ae1_the_portal_reads_are_fail_closed_as_approved_and_no_other_approved_route_has_changed_class():
    table = _table()
    assert len(table) == 77
    reads = {k for k, r in table.items() if r["approved_audit_class"] == "FAIL_CLOSED_READ"}
    actions = {k for k, r in table.items() if r["approved_audit_class"] == "FAIL_CLOSED_ACTION"}
    routine = {k for k, r in table.items() if r["approved_audit_class"] == "ROUTINE_READ"}
    assert (len(reads), len(actions), len(routine)) == (45, 29, 3)
    # Implemented: every approved fail-closed read under the portal prefix, and only those.
    portal_reads = {k for k in reads if k[1].startswith(PORTAL)}
    assert len(portal_reads) == 19
    assert ap._D08A_FAIL_CLOSED_READS == portal_reads == ap.GENERIC_ACCESS_ROWS
    for k in portal_reads:
        assert ap.classify(*k) == "fail_closed_read", k
    # Not implemented yet: the other 58 approved routes keep P01-E's class and behaviour.
    waiting = (reads - portal_reads) | actions | routine
    assert len(waiting) == 58 and waiting <= ap.UNRESOLVED
    for k in waiting:
        assert ap.classify(*k) == "unresolved", k
    assert ap._D08A_ROUTINE_READS == frozenset()
    # P01-E's own classes are untouched and the sets stay disjoint.
    assert ap._ASSIST_READS <= ap.FAIL_CLOSED_READS and len(ap._ASSIST_READS) == 4
    assert not (ap._ASSIST_READS & ap.GENERIC_ACCESS_ROWS)
    assert ap.FAIL_CLOSED_READS == ap._ASSIST_READS | ap.GENERIC_ACCESS_ROWS
    assert not (ap.FAIL_CLOSED_READS & ap.FAIL_CLOSED_ACTIONS) and not (ap.FAIL_CLOSED_READS & ap.ROUTINE_READS)
    assert not (ap.FAIL_CLOSED_READS & ap.UNRESOLVED)
    assert len(ap.ROUTINE_READS) == 13


# ---------------------------------------------------------------------------
# AE-2, AE-3: the fail-closed reads through the real application.

class _Refusing:
    """An audit store whose inserts fail: the fail-closed tier must refuse."""
    def __init__(self):
        self.attempts = 0

    async def insert_one(self, doc):
        self.attempts += 1
        raise RuntimeError("audit store unavailable (injected)")


def _super_admin(db):
    uid = uuid.uuid4().hex
    barn = uuid.uuid4().hex
    db.barns.insert_one({"id": barn, "name": "P01-E2 barn", "population": "customer"})
    db.users.insert_one({"id": uid, "email": f"p01e2-{uid[:8]}@example.com", "role": "admin", "barn_id": barn,
                         "platform_role": "super_admin", "role_status": "active", "account_status": "active",
                         "email_verified": True, "full_name": "P01-E2 Super"})
    token = establish_privileged_session(db, uid, role="admin", barn_id=barn)
    return uid, barn, {"Authorization": f"Bearer {token}"}


def _url(template: str, uid: str, barn: str) -> str:
    out = template
    for name, value in (("{user_id}", uid), ("{barn_id}", barn)):
        out = out.replace(name, value)
    out = re.sub(r"\{[^}]+\}", "p01e2-none", out)
    if out.endswith("/reports/export.csv"):
        out += "?type=facilities"  # the export requires its report type
    return out


@pytest.fixture
def actor(client, isolated_app_database):
    uid, barn, headers = _super_admin(isolated_app_database)
    return SimpleNamespace(db=isolated_app_database, client=client, uid=uid, barn=barn, headers=headers)


def _access_rows(db, template: str):
    return list(db.audit_log.find({"action": ACCESS_ACTION, "metadata.route": f"GET {template}"}))


# The reads that must answer 200 for a super admin on a plain store: the lists with no path id,
# the two detail routes given the actor's own ids, and the export.
ANSWERS_200 = frozenset({
    "/api/admin/portal/users", "/api/admin/portal/facilities", "/api/admin/portal/support",
    "/api/admin/portal/subscriptions", "/api/admin/portal/payments", "/api/admin/portal/dunning",
    "/api/admin/portal/billing-events", "/api/admin/portal/audit-logs", "/api/admin/portal/activity",
    "/api/admin/portal/alerts", "/api/admin/portal/horses", "/api/admin/portal/approvals",
    "/api/admin/portal/users/{user_id}", "/api/admin/portal/facilities/{barn_id}",
    "/api/admin/portal/reports/export.csv",
})


def test_ae2_every_fail_closed_read_writes_an_acknowledged_access_row_before_it_answers(actor):
    """Normal path on the local store: a 2xx answer always has exactly one
    `admin.read.access` row naming the route, the path ids and the query keys
    (no values, no record content); a refusal (404 on a placeholder id) writes
    none, because nothing was disclosed."""
    answered = []
    for method, template in sorted(ap.GENERIC_ACCESS_ROWS):
        before = len(_access_rows(actor.db, template))
        r = actor.client.get(_url(template, actor.uid, actor.barn), headers=actor.headers)
        rows = _access_rows(actor.db, template)
        if r.status_code < 400:
            answered.append(template)
            assert len(rows) == before + 1, (template, r.status_code)
            row = rows[-1]
            assert row["actor_user_id"] == actor.uid and row["outcome"] == "success"
            assert row["barn_id"] == audit.PLATFORM_AUDIT_BARN_ID
            assert row["metadata"]["required"] is True and "params" in row["metadata"]
            for v in row["metadata"]["params"].values():
                assert len(v) <= 64
            assert "query_values" not in row["metadata"]
        else:
            assert len(rows) == before, (template, r.status_code, r.text[:120])
        assert r.status_code != 500, (template, r.text[:200])
    missing = sorted(ANSWERS_200 - set(answered))
    assert not missing, missing
    # the export's row names its query key and not the value
    export = _access_rows(actor.db, "/api/admin/portal/reports/export.csv")[-1]
    assert export["metadata"]["query_keys"] == ["type"] and "facilities" not in str(export["metadata"])
    # the detail read's row names the record by its path id
    detail = _access_rows(actor.db, "/api/admin/portal/users/{user_id}")[-1]
    assert (detail["resource_type"], detail["resource_id"]) == ("user", actor.uid)
    # The four Assist reads keep their own required row and get no second one.
    for method, template in ap._ASSIST_READS:
        assert not _access_rows(actor.db, template)


def test_ae3_a_store_that_does_not_acknowledge_turns_every_fail_closed_read_into_a_503_with_nothing_disclosed(actor, monkeypatch):
    store = _Refusing()
    monkeypatch.setattr(audit, "db", SimpleNamespace(audit_log=store))
    audit.reset_health_for_tests()
    refused = []
    for method, template in sorted(ap.GENERIC_ACCESS_ROWS):
        r = actor.client.get(_url(template, actor.uid, actor.barn), headers=actor.headers)
        assert r.status_code != 200, (template, r.text[:160])
        if template in ANSWERS_200:
            assert r.status_code == 503, (template, r.status_code, r.text[:160])
            detail = r.json()["detail"]
            assert (detail["code"], detail["action"], detail["action_id"]) == ("audit_unavailable", ACCESS_ACTION, None), r.text[:160]
            assert actor.uid not in r.text and actor.barn not in r.text
            refused.append(template)
    assert sorted(refused) == sorted(ANSWERS_200)
    # each refused read tried its access row once; the handlers' own fail-open rows were lost too
    assert store.attempts >= len(ANSWERS_200)
    # The refusal is visible on the health indication (process-local, P01-E).
    h = audit.health()
    assert h["failures_in_window"] >= len(ANSWERS_200) and h["degraded"] is True


def test_ae3b_a_read_that_is_not_fail_closed_still_answers_when_the_store_is_down(actor, monkeypatch):
    """The route class refuses only the routes in GENERIC_ACCESS_ROWS: a routine read on the
    same router answers, writes no access row, and its lost row is counted."""
    store = _Refusing()
    monkeypatch.setattr(audit, "db", SimpleNamespace(audit_log=store))
    audit.reset_health_for_tests()
    r = actor.client.get("/api/admin/portal/kpis", headers=actor.headers)
    assert r.status_code == 200, r.text[:160]
    assert ap.classify("GET", "/api/admin/portal/kpis") == "routine_read"
    monkeypatch.undo()
    assert not _access_rows(actor.db, "/api/admin/portal/kpis")


def test_ae2b_access_rows_stay_out_of_the_dashboard_feed_and_are_in_the_full_trail(actor):
    """The feed's allowlist takes every `admin.` action, so the access rows are excluded by name:
    without that, each page view, the feed's own read included, would show in the feed."""
    for path in ("/api/admin/portal/users", "/api/admin/portal/activity", "/api/admin/portal/activity"):
        assert actor.client.get(path, headers=actor.headers).status_code == 200
    assert len(_access_rows(actor.db, "/api/admin/portal/activity")) == 2
    feed = actor.client.get("/api/admin/portal/activity?limit=100", headers=actor.headers).json()
    assert ACCESS_ACTION in feed["exclude_prefixes"]
    assert [i for i in feed["items"] if i["action"] == ACCESS_ACTION] == []
    # the full trail still shows them
    trail = actor.client.get(f"/api/admin/portal/audit-logs?action_prefix={ACCESS_ACTION}&limit=100", headers=actor.headers).json()
    assert len(trail["items"]) >= 4 and {i["action"] for i in trail["items"]} == {ACCESS_ACTION}


def test_ae2c_the_access_row_is_filed_with_the_platform_and_a_barn_reader_is_not_served_it(actor):
    """An audit row with a user is filed under that user's own barn unless the writer names one, and
    GET /api/audit-logs serves a barn's rows to its admins and managers. The access row names a
    platform route and the ids it read, so it is filed with the platform."""
    from core.auth import create_token
    manager = uuid.uuid4().hex
    actor.db.users.insert_one({"id": manager, "email": f"p01e2-mgr-{manager[:8]}@example.com", "role": "barn_manager",
                               "barn_id": actor.barn, "role_status": "active", "account_status": "active",
                               "email_verified": True, "full_name": "P01-E2 Manager"})
    assert actor.client.get(f"/api/admin/portal/users/{actor.uid}", headers=actor.headers).status_code == 200
    reader = {"Authorization": "Bearer " + create_token(manager, "barn_manager", actor.barn), "X-Active-Barn": actor.barn}
    first = actor.client.get("/api/audit-logs", headers=reader, params={"limit": 200})
    assert first.status_code == 200, first.text[:160]
    served = actor.client.get("/api/audit-logs", headers=reader, params={"limit": 200}).json()["items"]
    # the reader is served this barn's rows (its own first view among them) and no access row
    assert any(i["action"] == "audit_logs.view" and i["actor_user_id"] == manager for i in served)
    assert [i for i in served if i["action"] == ACCESS_ACTION] == []
    row = _access_rows(actor.db, "/api/admin/portal/users/{user_id}")[-1]
    assert row["barn_id"] == audit.PLATFORM_AUDIT_BARN_ID and row["barn_id"] != actor.barn
    # the portal's Audit Logs list, a platform read, still shows it
    trail = actor.client.get(f"/api/admin/portal/audit-logs?action_prefix={ACCESS_ACTION}&limit=100", headers=actor.headers).json()
    assert any(i["metadata"]["route"] == "GET /api/admin/portal/users/{user_id}" for i in trail["items"])


# ---------------------------------------------------------------------------
# AE-4: the route class's fail-open branch, reached through the class itself.

def _class_app():
    """A small app on AuditedRoute. None of its paths is a production route."""
    from fastapi import APIRouter, FastAPI, HTTPException
    from fastapi.responses import JSONResponse
    from fastapi.testclient import TestClient
    from core.audit_route import AuditedRoute

    router = APIRouter(route_class=AuditedRoute)

    @router.get("/test-only/routine/{thing_id}")
    async def routine(thing_id: str):
        return {"thing": thing_id}

    @router.get("/test-only/unlisted")
    async def unlisted():
        return {"ok": True}

    @router.get("/test-only/answers-404/{thing_id}")
    async def answers_404(thing_id: str):
        return JSONResponse({"detail": "not here"}, status_code=404)

    @router.get("/test-only/raises-404/{thing_id}")
    async def raises_404(thing_id: str):
        raise HTTPException(404, "not here")

    app = FastAPI()
    app.include_router(router, prefix="/api")
    return TestClient(app)


ROUTINE_KEY = ("GET", "/api/test-only/routine/{thing_id}")


def test_ae4_a_routine_read_answers_when_the_store_refuses_and_the_lost_access_row_is_counted(monkeypatch):
    assert ap._D08A_ROUTINE_READS == frozenset()  # no production route reaches this branch yet
    monkeypatch.setattr(ap, "_D08A_ROUTINE_READS", frozenset({ROUTINE_KEY}))
    store = _Refusing()
    monkeypatch.setattr(audit, "db", SimpleNamespace(audit_log=store))
    audit.reset_health_for_tests()
    c = _class_app()
    r = c.get("/api/test-only/routine/t-1?colour=bay")
    assert r.status_code == 200 and r.json() == {"thing": "t-1"}
    assert store.attempts == 1 and audit.health()["failures_in_window"] == 1
    # a route in neither set writes nothing, whatever the store does
    assert c.get("/api/test-only/unlisted").status_code == 200
    assert store.attempts == 1


def test_ae4b_a_routine_read_leaves_a_fail_open_access_row_on_a_working_store(monkeypatch):
    monkeypatch.setattr(ap, "_D08A_ROUTINE_READS", frozenset({ROUTINE_KEY}))
    rows = fake_audit_store(monkeypatch)
    c = _class_app()
    assert c.get("/api/test-only/routine/t-1?colour=bay").status_code == 200
    assert c.get("/api/test-only/unlisted").status_code == 200
    assert len(rows.rows) == 1
    row = rows.rows[0]
    assert row["action"] == ACCESS_ACTION and row["outcome"] == "success"
    assert (row["resource_type"], row["resource_id"]) == ("thing", "t-1")
    assert row["barn_id"] == audit.PLATFORM_AUDIT_BARN_ID
    assert row["metadata"] == {"route": "GET /api/test-only/routine/{thing_id}", "params": {"thing_id": "t-1"},
                               "query_keys": ["colour"], "required": False}
    # query keys are the caller's text: each is cut to 64 characters and at most 20 are kept
    many = "&".join(f"k{i:02d}=1" for i in range(25)) + "&" + "x" * 100 + "=1&colour=bay&colour=grey"
    assert c.get(f"/api/test-only/routine/t-2?{many}").status_code == 200
    keys = rows.rows[-1]["metadata"]["query_keys"]
    assert len(keys) == 20 and keys == sorted(keys) and len(set(keys)) == 20 and all(len(k) <= 64 for k in keys)
    assert keys[0] == "colour"
    # the long key above sorts past the twentieth, so the cut is checked on a request of its own
    assert c.get("/api/test-only/routine/t-3?" + "y" * 100 + "=1").status_code == 200
    assert rows.rows[-1]["metadata"]["query_keys"] == ["y" * 64]
    # a path id is the caller's text too: 64 characters are kept, in the row's resource and in its params
    long_id = "t" * 100
    assert c.get(f"/api/test-only/routine/{long_id}").status_code == 200
    last = rows.rows[-1]
    assert last["resource_id"] == "t" * 64 and last["metadata"]["params"] == {"thing_id": "t" * 64}


def test_ae4c_the_same_route_refuses_once_it_is_in_the_fail_closed_set(monkeypatch):
    """The two branches differ only by which set names the route: the same read is refused,
    with nothing returned, when the route is in GENERIC_ACCESS_ROWS and the store refuses."""
    monkeypatch.setattr(ap, "GENERIC_ACCESS_ROWS", frozenset({ROUTINE_KEY}))
    store = _Refusing()
    monkeypatch.setattr(audit, "db", SimpleNamespace(audit_log=store))
    audit.reset_health_for_tests()
    r = _class_app().get("/api/test-only/routine/t-1")
    assert r.status_code == 503 and r.json()["detail"]["code"] == "audit_unavailable"
    assert "t-1" not in r.text and store.attempts == 1


def test_ae4d_a_read_that_does_not_answer_writes_no_access_row_and_keeps_its_own_status(monkeypatch):
    """The access row records a read that was answered. A read that ends in a refusal, returned or
    raised, discloses nothing: no row is written for it, and a store that is down does not turn its
    own status into a 503."""
    keys = frozenset({("GET", "/api/test-only/answers-404/{thing_id}"), ("GET", "/api/test-only/raises-404/{thing_id}")})
    monkeypatch.setattr(ap, "GENERIC_ACCESS_ROWS", keys)
    store = _Refusing()
    monkeypatch.setattr(audit, "db", SimpleNamespace(audit_log=store))
    audit.reset_health_for_tests()
    c = _class_app()
    for path in ("/api/test-only/answers-404/t-1", "/api/test-only/raises-404/t-1"):
        r = c.get(path)
        assert r.status_code == 404 and r.json() == {"detail": "not here"}, (path, r.status_code, r.text[:120])
    assert store.attempts == 0
    # and on a working store the same two reads leave no row
    rows = fake_audit_store(monkeypatch)
    for path in ("/api/test-only/answers-404/t-1", "/api/test-only/raises-404/t-1"):
        assert c.get(path).status_code == 404
    assert rows.rows == []
