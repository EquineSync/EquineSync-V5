"""P01-E2 (ADM-005 part 2, D-08a): the Founder-approved audit classes, as far as they are implemented.

The Founder classified 77 routes on 18 Oct 2026 (decisions/founder_decisions_2026-10-18/
audit_route_classifications_approved.csv). This file holds core/audit_policy.py to that table
for the 19 portal reads that return per-customer rows or the audit trail and the four G1b admin
editor sources. AE-1 checks the policy module against the table. AE-2 and AE-3 exercise the portal
reads and G1b exercises the editor sources, each against a record that exists on the local database: an
access row is acknowledged before the answer leaves, and a store that does not acknowledge turns
the read into a 503 that carries no record content. AE-4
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
PORTAL_ACCESS_ROWS = {k for k in ap.GENERIC_ACCESS_ROWS if k[1].startswith(PORTAL)}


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
    portal_reads = {k for k in reads if k[1].startswith(PORTAL)}
    editor_sources = {k for k in reads if k[1].startswith("/api/editor-sources/")}
    assert len(portal_reads) == 19 and PORTAL_ACCESS_ROWS == portal_reads
    assert len(editor_sources) == 4
    implemented = portal_reads | editor_sources
    assert ap._D08A_FAIL_CLOSED_READS == implemented == ap.GENERIC_ACCESS_ROWS
    for k in implemented:
        assert ap.classify(*k) == "fail_closed_read", k
    waiting = (reads - implemented) | actions | routine
    assert len(waiting) == 54 and waiting <= ap.UNRESOLVED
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


def test_ae1b_each_of_the_19_is_served_by_the_audited_route_class_under_the_policys_own_key(client):
    """The access row is written by the route class, keyed by (method, route template). A read
    registered on a router without that class, or whose template differs from the policy's key
    (a missing prefix, say), would answer with no row and no error. Check the mounted class
    and key for every portal and editor-source read in the access-row inventory."""
    from core.audit_route import AuditedRoute
    served = {}
    for route in client.app.routes:
        for method in getattr(route, "methods", None) or ():
            served.setdefault((method, getattr(route, "path", None)), route)   # the first match is the one served
    for key in sorted(ap.GENERIC_ACCESS_ROWS):
        assert key in served, key
        assert isinstance(served[key], AuditedRoute), key


# The resource each of the 19 names on its access row: the six with a path parameter. The other
# thirteen (the lists and the export) name none.
RESOURCE = {
    "/api/admin/portal/users/{user_id}": ("user", "{user_id}"),
    "/api/admin/portal/facilities/{barn_id}": ("barn", "{barn_id}"),
    "/api/admin/portal/horses/{horse_id}/ledger-summary": ("horse", "{horse_id}"),
    "/api/admin/portal/subscriptions/{admin_ref}": ("subscription_ref", "{admin_ref}"),
    "/api/admin/portal/support/{ticket_ref}": ("support_ticket_ref", "{ticket_ref}"),
    "/api/admin/portal/audit-logs/{audit_ref}": ("audit_log_ref", "{audit_ref}"),
}


def test_ae1c_every_path_parameter_of_a_route_with_an_access_row_has_a_named_resource_type():
    """The row's resource type comes from a table, by parameter, and the rows are permanent. A
    route added to either set with a parameter the table does not name, or one whose parameter
    would give it another route's label, fails here until its label is stated."""
    from core import audit_route
    named = {}
    for method, template in sorted(ap.GENERIC_ACCESS_ROWS | ap._D08A_ROUTINE_READS):
        names = re.findall(r"\{([^}:]+)", template)
        assert len(names) <= 1, template
        for name in names:
            assert name in audit_route._RESOURCE_TYPES, (template, name)
            named[template] = (audit_route._RESOURCE_TYPES[name], "{%s}" % name)
    assert named == RESOURCE
    assert sorted(audit_route._RESOURCE_TYPES) == sorted(n.strip("{}") for _, n in RESOURCE.values())


# ---------------------------------------------------------------------------
# AE-2, AE-3: the fail-closed reads through the real application.

class _Refusing:
    """An audit store whose inserts fail: the fail-closed tier must refuse."""
    def __init__(self):
        self.attempts = 0
        self.actions = []

    async def insert_one(self, doc):
        self.attempts += 1
        self.actions.append(doc.get("action"))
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


def _records(client, db, uid: str, barn: str, headers: dict) -> dict:
    """One record that exists for every path id the 19 take, so each read answers."""
    now = "2026-12-01T00:00:00+00:00"
    horse = uuid.uuid4().hex
    db.horses.insert_one({"id": horse, "name": "P01-E2 horse", "barn_id": barn, "status": "active", "created_at": now})
    sub = f"sub_p01e2{uuid.uuid4().hex[:12]}"
    sub_oid = db.subscriptions.insert_one({
        "id": sub, "barn_id": barn, "owner_user_id": uid, "plan_id": "starter_barn", "plan_tier_code": "starter_barn",
        "stripe_subscription_id": sub, "status": "active", "billing_cycle": "monthly",
        "created_at": now, "updated_at": now, "last_event_at": now}).inserted_id
    made = client.post("/api/support/tickets", headers=headers,
                       json={"subject": "P01-E2 ticket", "message": "A ticket for the detail read to open."})
    assert made.status_code == 201, made.text[:200]
    ticket_oid = db.support_tickets.find_one({"submitter_user_id": uid})["_id"]
    ticket_row = db.audit_log.find_one({"actor_user_id": uid})   # the row the ticket left (written fail-open)
    assert ticket_row, "the ticket's own audit row was not saved, so there is no audit row to open"
    audit_oid = ticket_row["_id"]
    return {"{user_id}": uid, "{barn_id}": barn, "{horse_id}": horse, "{admin_ref}": f"as_{sub_oid}",
            "{ticket_ref}": f"st_{ticket_oid}", "{audit_ref}": f"al_{audit_oid}"}


def _url(template: str, ids: dict) -> str:
    out = template
    for name, value in ids.items():
        out = out.replace(name, value)
    assert "{" not in out, out
    if out.endswith("/reports/export.csv"):
        out += "?type=facilities"  # the export requires its report type
    return out


@pytest.fixture
def actor(client, isolated_app_database):
    uid, barn, headers = _super_admin(isolated_app_database)
    ids = _records(client, isolated_app_database, uid, barn, headers)
    return SimpleNamespace(db=isolated_app_database, client=client, uid=uid, barn=barn, headers=headers, ids=ids)


def _access_rows(db, template: str):
    return list(db.audit_log.find({"action": ACCESS_ACTION, "metadata.route": f"GET {template}"}))


def test_ae2_every_fail_closed_read_writes_an_acknowledged_access_row_before_it_answers(actor):
    """On the local store every one of the 19, read against a record that exists, answers 200 and
    leaves exactly one `admin.read.access` row, filed with the platform, holding the route, the
    path ids, the query keys and their number, and nothing else; the six that read one record
    name it by the table's type. A read of a record that does not exist answers 404 and leaves
    none."""
    for method, template in sorted(PORTAL_ACCESS_ROWS):
        before = len(_access_rows(actor.db, template))
        r = actor.client.get(_url(template, actor.ids), headers=actor.headers)
        assert r.status_code == 200, (template, r.status_code, r.text[:200])
        rows = _access_rows(actor.db, template)
        assert len(rows) == before + 1, template
        row = rows[-1]
        assert row["actor_user_id"] == actor.uid and row["outcome"] == "success", template
        assert row["barn_id"] == audit.PLATFORM_AUDIT_BARN_ID, template
        assert set(row["metadata"]) == {"route", "params", "query_keys", "query_keys_total", "required"}, template
        assert row["metadata"]["query_keys_total"] == len(row["metadata"]["query_keys"]), template
        assert row["metadata"]["required"] is True, template
        want = {n.strip("{}"): v for n, v in actor.ids.items() if n in template}
        assert row["metadata"]["params"] == want, template
        kind, name = RESOURCE.get(template, (None, None))
        assert (row.get("resource_type"), row.get("resource_id")) == (kind, actor.ids.get(name)), template
    # the export's row names its query key and not the value
    export = _access_rows(actor.db, "/api/admin/portal/reports/export.csv")[-1]
    assert export["metadata"]["query_keys"] == ["type"] and "facilities" not in str(export["metadata"])
    # a record that does not exist: 404 and no row
    before = len(_access_rows(actor.db, "/api/admin/portal/users/{user_id}"))
    assert actor.client.get("/api/admin/portal/users/p01e2-none", headers=actor.headers).status_code == 404
    assert len(_access_rows(actor.db, "/api/admin/portal/users/{user_id}")) == before


def test_ae3_a_store_that_does_not_acknowledge_turns_every_fail_closed_read_into_a_503_with_nothing_disclosed(actor, monkeypatch):
    """Every one of the 19, read against a record that exists, is refused with a 503 that carries
    none of the record: the body is the refusal alone. (A record that does not exist still answers
    404 while the store is down, so the two statuses do tell whether an id exists.)"""
    store = _Refusing()
    monkeypatch.setattr(audit, "db", SimpleNamespace(audit_log=store))
    audit.reset_health_for_tests()
    for method, template in sorted(PORTAL_ACCESS_ROWS):
        r = actor.client.get(_url(template, actor.ids), headers=actor.headers)
        assert r.status_code == 503, (template, r.status_code, r.text[:160])
        assert set(r.json()) == {"detail"}, template
        detail = r.json()["detail"]
        assert set(detail) == {"code", "message", "action", "action_id"}, (template, sorted(detail))
        assert (detail["code"], detail["action"], detail["action_id"]) == ("audit_unavailable", ACCESS_ACTION, None), r.text[:160]
        for value in actor.ids.values():
            assert value not in r.text, (template, value)
    # each refused read tried its access row once
    assert store.actions.count(ACCESS_ACTION) == len(PORTAL_ACCESS_ROWS) == 19
    # The refusal is visible on the health indication (process-local, P01-E).
    h = audit.health()
    assert h["failures_in_window"] >= 19 and h["degraded"] is True
    assert actor.client.get("/api/admin/portal/users/p01e2-none", headers=actor.headers).status_code == 404
    assert store.actions.count(ACCESS_ACTION) == 19   # the 404 tried no access row


@pytest.fixture
def editor_source_targets(actor):
    facility_id = uuid.uuid4().hex
    actor.db.barns.insert_one({
        "id": facility_id, "name": "G1b review barn", "contact_email": "g1b-barn@example.com",
        "population": "customer",
    })
    user_id = uuid.uuid4().hex
    actor.db.users.insert_one({
        "id": user_id, "full_name": "G1b review user", "email": f"g1b-{user_id}@example.com",
        "role": "horse_owner", "barn_id": facility_id,
    })
    return {"facility": facility_id, "user": user_id, "ticket": actor.ids["{ticket_ref}"]}


@pytest.mark.parametrize(
    ("adapter", "target", "field", "expected"),
    [
        ("admin_facility_editor", "facility", "contact_email", "g1b-barn@example.com"),
        ("admin_facility_status_editor", "facility", "name", "G1b review barn"),
        ("admin_support_editor", "ticket", "subject", "P01-E2 ticket"),
        ("admin_user_action_editor", "user", "full_name", "G1b review user"),
    ],
    ids=["facility", "facility-status", "support", "user-action"],
)
@pytest.mark.parametrize("store_down", [False, True], ids=["acknowledged", "audit-outage"])
def test_g1b_editor_source_requires_acknowledged_access(
    actor, editor_source_targets, monkeypatch, adapter, target, field, expected, store_down,
):
    path = f"/api/editor-sources/{adapter}"
    subject_id = editor_source_targets[target]
    params = {"subject_id": subject_id, "review": "true"}
    if store_down:
        store = _Refusing()
        monkeypatch.setattr(audit, "db", SimpleNamespace(audit_log=store))

    response = actor.client.get(path, headers=actor.headers, params=params)
    rows = [row for row in _access_rows(actor.db, path) if row["actor_user_id"] == actor.uid]

    if store_down:
        assert response.status_code == 503
        assert response.json() == {"detail": audit.AuditUnavailable(ACCESS_ACTION).detail}
        assert store.actions.count(ACCESS_ACTION) == 1
        assert rows == []
        return

    assert response.status_code == 200
    body = response.json()
    assert body["source_version"]
    assert body["review"][0]["values"][field] == expected
    assert len(rows) == 1
    row = rows[0]
    assert row["barn_id"] == audit.PLATFORM_AUDIT_BARN_ID
    assert row["outcome"] == "success"
    assert (row.get("resource_type"), row.get("resource_id")) == (None, None)
    assert row["metadata"] == {
        "route": f"GET {path}",
        "params": {},
        "query_keys": ["review", "subject_id"],
        "query_keys_total": 2,
        "required": True,
    }
    assert subject_id not in str(row)
    assert expected not in str(row)


class TestG1cBarnFeeAudit:
    @pytest.fixture
    def outage_store(self):
        audit.reset_health_for_tests()
        yield _Refusing()
        audit.reset_health_for_tests()

    @staticmethod
    def assert_access_row(rows, actor, path, query_keys, required):
        assert len(rows) == 1
        row = rows[0]
        assert row["actor_user_id"] == actor.uid and row["barn_id"] == audit.PLATFORM_AUDIT_BARN_ID
        assert row["outcome"] == "success"
        assert (row.get("resource_type"), row.get("resource_id")) == (None, None)
        assert row["metadata"] == {
            "route": f"GET {path}", "params": {}, "query_keys": query_keys,
            "query_keys_total": len(query_keys), "required": required,
        }
        assert actor.barn not in str(row)

    def test_defaults_remain_available_and_report_audit_outage(self, actor, monkeypatch, outage_store):
        path = "/api/admin/billing/barn-platform-fee"
        healthy = actor.client.get(path, headers=actor.headers)
        assert healthy.status_code == 200
        policy = healthy.json()
        assert policy["default"]["source"] == "platform_default"
        assert policy["default"]["mode"] == "default"
        assert policy["preview"]
        rows = _access_rows(actor.db, path)

        monkeypatch.setattr(audit, "db", SimpleNamespace(audit_log=outage_store))
        degraded = actor.client.get(path, headers=actor.headers)
        assert degraded.status_code == 200
        assert degraded.json() == policy
        assert outage_store.actions == [ACCESS_ACTION]
        health = audit.health()
        assert health["degraded"] and health["failures_in_window"] == 1

        self.assert_access_row(rows, actor, path, [], required=False)

    def test_revenue_is_withheld_on_audit_outage(self, actor, monkeypatch, outage_store):
        path = "/api/admin/billing/barn-platform-fee/revenue"
        for barn, live, cents in [(actor.barn, True, 125), (actor.barn, False, 75), (uuid.uuid4().hex, True, 450)]:
            actor.db.invoices.insert_one({
                "id": uuid.uuid4().hex, "barn_id": barn, "platform_fee_status": "collected",
                "platform_fee_is_live": live, "platform_fee_collected_cents": cents,
            })
        params = {"barn_id": actor.barn}
        healthy = actor.client.get(path, headers=actor.headers, params=params)
        assert healthy.status_code == 200
        report = healthy.json()
        assert report["barn_id"] == actor.barn
        assert report["revenue_cents"] == report["live"]["net_cents"] == 125
        assert report["excluded_test_mode_cents"] == report["test_mode"]["net_cents"] == 75
        rows = _access_rows(actor.db, path)

        monkeypatch.setattr(audit, "db", SimpleNamespace(audit_log=outage_store))
        withheld = actor.client.get(path, headers=actor.headers, params=params)
        assert withheld.status_code == 503
        assert withheld.json() == {"detail": audit.AuditUnavailable(ACCESS_ACTION).detail}
        assert outage_store.actions == [ACCESS_ACTION]

        self.assert_access_row(rows, actor, path, ["barn_id"], required=True)


def test_ae3b_a_read_that_is_not_fail_closed_still_answers_when_the_store_is_down(actor, monkeypatch):
    """The route class refuses only the routes in GENERIC_ACCESS_ROWS: a routine read on the
    same router answers, writes no access row, and its lost row is counted."""
    store = _Refusing()
    monkeypatch.setattr(audit, "db", SimpleNamespace(audit_log=store))
    audit.reset_health_for_tests()
    r = actor.client.get("/api/admin/portal/kpis", headers=actor.headers)
    assert r.status_code == 200, r.text[:160]
    assert ap.classify("GET", "/api/admin/portal/kpis") == "routine_read"
    # the handler's own row was tried and lost, and counted; no access row was tried
    assert store.actions == ["admin.portal.read.kpis"]
    assert audit.health()["failures_in_window"] == 1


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

    @router.get("/test-only/routine-user/{user_id}")
    async def routine_user(user_id: str):
        return {"user": user_id}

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
    # `thing_id` is not in the table of resource types, so the row names no resource
    assert (row.get("resource_type"), row.get("resource_id")) == (None, None)
    assert row["barn_id"] == audit.PLATFORM_AUDIT_BARN_ID
    assert row["metadata"] == {"route": "GET /api/test-only/routine/{thing_id}", "params": {"thing_id": "t-1"},
                               "query_keys": ["colour"], "query_keys_total": 1, "required": False}
    # query keys are the caller's text: each is cut to 64 characters and at most 20 are kept;
    # the row says how many distinct keys there were, so a list that was cut shows it
    many = ("&".join(f"k{i:02d}=1" for i in range(25)) + "&" + "x" * 100 + "=1&" + "x" * 64 + "b=1"
            + "&colour=bay&colour=grey")
    assert c.get(f"/api/test-only/routine/t-2?{many}").status_code == 200
    keys = rows.rows[-1]["metadata"]["query_keys"]
    assert len(keys) == 20 and keys == sorted(keys) and len(set(keys)) == 20 and all(len(k) <= 64 for k in keys)
    assert keys[0] == "colour"
    # 25 numbered, colour once, and the two long keys once: they are the same key after the cut to 64
    assert rows.rows[-1]["metadata"]["query_keys_total"] == 27
    # the long key above sorts past the twentieth, so the cut is checked on a request of its own
    assert c.get("/api/test-only/routine/t-3?" + "y" * 100 + "=1").status_code == 200
    assert rows.rows[-1]["metadata"]["query_keys"] == ["y" * 64]
    assert rows.rows[-1]["metadata"]["query_keys_total"] == 1
    # a path id is the caller's text too: 64 characters are kept in the row's params
    long_id = "t" * 100
    assert c.get(f"/api/test-only/routine/{long_id}").status_code == 200
    last = rows.rows[-1]
    assert last.get("resource_id") is None and last["metadata"]["params"] == {"thing_id": "t" * 64}
    # and in the row's resource, for a parameter the table names
    monkeypatch.setattr(ap, "_D08A_ROUTINE_READS", frozenset({("GET", "/api/test-only/routine-user/{user_id}")}))
    assert c.get("/api/test-only/routine-user/" + "u" * 100).status_code == 200
    last = rows.rows[-1]
    assert (last["resource_type"], last["resource_id"]) == ("user", "u" * 64)
    assert last["metadata"]["params"] == {"user_id": "u" * 64}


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
