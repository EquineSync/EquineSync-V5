"""P01-E2 (ADM-005 part 2, D-08a): the Founder-approved audit classes, as far as they are implemented.

The Founder classified 77 routes on 18 Oct 2026 (decisions/founder_decisions_2026-10-18/
audit_route_classifications_approved.csv). This file holds core/audit_policy.py to that table
for the classes implemented so far: the 19 portal reads that return per-customer rows or the
audit trail. AE-1 checks the policy module against the table. AE-2 and AE-3 exercise those
reads through the real application on the local database, each against a record that exists: an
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
EDITOR_SOURCES = "/api/editor-sources/admin_"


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
    # Implemented: every approved fail-closed read under the portal prefix (G1a) and the four admin
    # editor sources (G1b), and only those.
    portal_reads = {k for k in reads if k[1].startswith(PORTAL)}
    editor_sources = {k for k in reads if k[1].startswith(EDITOR_SOURCES)}
    assert (len(portal_reads), len(editor_sources)) == (19, 4)
    implemented = portal_reads | editor_sources
    assert ap._D08A_FAIL_CLOSED_READS == implemented == ap.GENERIC_ACCESS_ROWS
    for k in implemented:
        assert ap.classify(*k) == "fail_closed_read", k
    # Not implemented yet: the other 54 approved routes keep P01-E's class and behaviour.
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


def test_ae1b_each_fail_closed_read_is_served_by_the_audited_route_class_under_the_policys_own_key(client):
    """The access row is written by the route class, keyed by (method, route template). A read
    registered on a router without that class, or whose template differs from the policy's key
    (a missing prefix, say), would answer with no row and no error. This holds every one of the
    23 to both, whether or not a record exists for it."""
    from core.audit_route import AuditedRoute
    served = {}
    for route in client.app.routes:
        for method in getattr(route, "methods", None) or ():
            served.setdefault((method, getattr(route, "path", None)), route)   # the first match is the one served
    for key in sorted(ap.GENERIC_ACCESS_ROWS):
        assert key in served, key
        assert isinstance(served[key], AuditedRoute), key


# The resource each of the 19 portal reads names on its access row: the six with a path parameter.
# The other thirteen (the lists and the export) name none. The four editor sources take no path
# parameter; their row is labelled by a query value (QUERY_RESOURCE below).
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


# G1b: each admin editor source names its record by the `subject_id` query value; the row keeps
# that value as its resource, by this type, and no other query value.
QUERY_RESOURCE = {
    "/api/editor-sources/admin_facility_editor": ("barn", "{barn_id}"),
    "/api/editor-sources/admin_facility_status_editor": ("barn", "{barn_id}"),
    "/api/editor-sources/admin_support_editor": ("support_ticket_ref", "{ticket_ref}"),
    "/api/editor-sources/admin_user_action_editor": ("user", "{user_id}"),
}


def _url(template: str, ids: dict) -> str:
    out = template
    for name, value in ids.items():
        out = out.replace(name, value)
    assert "{" not in out, out
    if out.endswith("/reports/export.csv"):
        out += "?type=facilities"  # the export requires its report type
    if template in QUERY_RESOURCE:
        out += "?subject_id=" + ids[QUERY_RESOURCE[template][1]]
    return out


@pytest.fixture
def actor(client, isolated_app_database):
    uid, barn, headers = _super_admin(isolated_app_database)
    ids = _records(client, isolated_app_database, uid, barn, headers)
    return SimpleNamespace(db=isolated_app_database, client=client, uid=uid, barn=barn, headers=headers, ids=ids)


def _access_rows(db, template: str):
    return list(db.audit_log.find({"action": ACCESS_ACTION, "metadata.route": f"GET {template}"}))


def test_ae2_every_fail_closed_read_writes_an_acknowledged_access_row_before_it_answers(actor):
    """On the local store every one of the 23, read against a record that exists, answers 200 and
    leaves exactly one `admin.read.access` row, filed with the platform, holding the route, the
    path ids, the query keys and their number, and nothing else; the six portal reads that read
    one record name it by the table's type, and the four editor sources by their `subject_id`.
    A read of a record that does not exist answers 404 and leaves none."""
    for method, template in sorted(ap.GENERIC_ACCESS_ROWS):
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
        kind, name = RESOURCE.get(template) or QUERY_RESOURCE.get(template) or (None, None)
        assert (row.get("resource_type"), row.get("resource_id")) == (kind, actor.ids.get(name)), template
        if template in QUERY_RESOURCE:   # the key is kept, and its value only as the resource
            assert row["metadata"]["query_keys"] == ["subject_id"] and row["metadata"]["params"] == {}, template
    # the export's row names its query key and not the value
    export = _access_rows(actor.db, "/api/admin/portal/reports/export.csv")[-1]
    assert export["metadata"]["query_keys"] == ["type"] and "facilities" not in str(export["metadata"])
    # a record that does not exist: 404 and no row
    before = len(_access_rows(actor.db, "/api/admin/portal/users/{user_id}"))
    assert actor.client.get("/api/admin/portal/users/p01e2-none", headers=actor.headers).status_code == 404
    assert len(_access_rows(actor.db, "/api/admin/portal/users/{user_id}")) == before


def test_ae3_a_store_that_does_not_acknowledge_turns_every_fail_closed_read_into_a_503_with_nothing_disclosed(actor, monkeypatch):
    """Every one of the 23, read against a record that exists, is refused with a 503 that carries
    none of the record: the body is the refusal alone. (A record that does not exist still answers
    404 while the store is down, so the two statuses do tell whether an id exists.)"""
    store = _Refusing()
    monkeypatch.setattr(audit, "db", SimpleNamespace(audit_log=store))
    audit.reset_health_for_tests()
    for method, template in sorted(ap.GENERIC_ACCESS_ROWS):
        r = actor.client.get(_url(template, actor.ids), headers=actor.headers)
        assert r.status_code == 503, (template, r.status_code, r.text[:160])
        assert set(r.json()) == {"detail"}, template
        detail = r.json()["detail"]
        assert set(detail) == {"code", "message", "action", "action_id"}, (template, sorted(detail))
        assert (detail["code"], detail["action"], detail["action_id"]) == ("audit_unavailable", ACCESS_ACTION, None), r.text[:160]
        for value in actor.ids.values():
            assert value not in r.text, (template, value)
    # each refused read tried its access row once
    assert store.actions.count(ACCESS_ACTION) == len(ap.GENERIC_ACCESS_ROWS) == 23
    # The refusal is visible on the health indication (process-local, P01-E).
    h = audit.health()
    assert h["failures_in_window"] >= 23 and h["degraded"] is True
    assert actor.client.get("/api/admin/portal/users/p01e2-none", headers=actor.headers).status_code == 404
    assert store.actions.count(ACCESS_ACTION) == 23   # the 404 tried no access row


# G1b counterparts of #1970's eight cases (0851c695): each mounted admin editor source, read for
# review against a record that exists, with an acknowledged store and with an audit outage. Under the
# 14 Dec ruling on #1952 the row names the record by its `subject_id`; it holds none of the record.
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
    ("adapter", "target", "field", "expected", "kind"),
    [
        ("admin_facility_editor", "facility", "contact_email", "g1b-barn@example.com", "barn"),
        ("admin_facility_status_editor", "facility", "name", "G1b review barn", "barn"),
        ("admin_support_editor", "ticket", "subject", "P01-E2 ticket", "support_ticket_ref"),
        ("admin_user_action_editor", "user", "full_name", "G1b review user", "user"),
    ],
    ids=["facility", "facility-status", "support", "user-action"],
)
@pytest.mark.parametrize("store_down", [False, True], ids=["acknowledged", "audit-outage"])
def test_g1b_editor_source_requires_acknowledged_access(
    actor, editor_source_targets, monkeypatch, adapter, target, field, expected, kind, store_down,
):
    path = f"/api/editor-sources/{adapter}"
    subject_id = editor_source_targets[target]
    params = {"subject_id": subject_id, "review": "true"}
    if store_down:
        store = _Refusing()
        monkeypatch.setattr(audit, "db", SimpleNamespace(audit_log=store))
        audit.reset_health_for_tests()

    response = actor.client.get(path, headers=actor.headers, params=params)
    rows = [row for row in _access_rows(actor.db, path) if row["actor_user_id"] == actor.uid]

    if store_down:
        assert response.status_code == 503, response.text[:200]
        assert response.json() == {"detail": audit.AuditUnavailable(ACCESS_ACTION).detail}
        assert store.actions.count(ACCESS_ACTION) == 1
        assert rows == []
        assert expected not in response.text and subject_id not in response.text
        return

    assert response.status_code == 200, response.text[:200]
    body = response.json()
    assert body["source_version"]
    assert body["review"][0]["values"][field] == expected
    assert len(rows) == 1
    row = rows[0]
    assert row["barn_id"] == audit.PLATFORM_AUDIT_BARN_ID
    assert row["outcome"] == "success"
    assert (row.get("resource_type"), row.get("resource_id")) == (kind, subject_id)
    assert row["metadata"] == {
        "route": f"GET {path}",
        "params": {},
        "query_keys": ["review", "subject_id"],
        "query_keys_total": 2,
        "required": True,
    }
    assert expected not in str(row)   # the record itself is never in its access row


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


# ---------------------------------------------------------------------------
# AE-5 (G1b): the four admin editor sources name their record by a query value. The row keeps
# that one value, by a closed table keyed by method and route template, and nothing else.

# Routes served by the audited route class that take `subject_id` but are in neither access-row set,
# so they write no access row and keep no subject. Each entry needs its reason; an entry cannot also
# be in an access-row set (ae5b): a route promoted to one must be labelled in the table first.
SUBJECT_UNLABELLED = {
    ("GET", "/api/editor-sources/provider_reminder_editor"):
        "The provider reminder router uses AuditedRoute for its awaited permission.denied rows (P01-E, "
        "routes/provider_care_reminders.py). Its editor source is in neither access-row set and writes no access row.",
}


def test_ae5_the_query_table_is_closed_and_labels_only_the_four_editor_sources():
    from core import audit_route
    assert audit_route._QUERY_RESOURCES == {("GET", t): ("subject_id", kind) for t, (kind, _) in QUERY_RESOURCE.items()}
    # every key is a fail-closed read, and every type is one the path table already uses
    assert set(audit_route._QUERY_RESOURCES) <= ap.GENERIC_ACCESS_ROWS
    assert {kind for _, kind in audit_route._QUERY_RESOURCES.values()} <= set(audit_route._RESOURCE_TYPES.values())
    # keyed by method and template only: another method, another route, or a missing value gives none
    q = {"subject_id": "b-1", "review": "true"}
    assert audit_route._query_resource("GET", "/api/editor-sources/admin_facility_editor", q) == ("barn", "b-1")
    assert audit_route._query_resource("get", "/api/editor-sources/admin_facility_editor", q) == ("barn", "b-1")
    assert audit_route._query_resource("POST", "/api/editor-sources/admin_facility_editor", q) == (None, None)
    assert audit_route._query_resource("GET", "/api/editor-sources/workspace_module", q) == (None, None)
    assert audit_route._query_resource("GET", "/api/editor-sources/admin_facility_editor", {"review": "true"}) == (None, None)
    assert audit_route._query_resource("GET", "/api/editor-sources/admin_facility_editor", {"subject_id": ""}) == (None, None)


def test_ae5b_every_route_that_can_write_an_access_row_and_takes_subject_id_is_labelled_or_excluded(client):
    """A route that can write an access row (served by the audited route class, or named by either
    access-row set) and takes `subject_id` names its record by it. Such a route is in the table or
    in SUBJECT_UNLABELLED with its reason, so a later editor source cannot write unlabelled rows.
    The customer-tier editor sources are not served by the audited route class and write none."""
    from core.audit_route import AuditedRoute, _QUERY_RESOURCES
    can_write, others = set(), 0
    for route in client.app.routes:
        dependant = getattr(route, "dependant", None)
        if dependant is None or "subject_id" not in {p.name for p in dependant.query_params}:
            continue
        for method in (route.methods or set()) - {"HEAD", "OPTIONS"}:
            key = (method, route.path)
            if isinstance(route, AuditedRoute) or key in ap.GENERIC_ACCESS_ROWS or key in ap._D08A_ROUTINE_READS:
                can_write.add(key)
            else:
                others += 1
    for key in sorted(can_write):
        assert key in _QUERY_RESOURCES or key in SUBJECT_UNLABELLED, key
    assert can_write == set(_QUERY_RESOURCES) | set(SUBJECT_UNLABELLED)
    for key, reason in SUBJECT_UNLABELLED.items():
        assert reason.strip(), key
        assert key not in ap.GENERIC_ACCESS_ROWS and key not in ap._D08A_ROUTINE_READS, key
    assert others > 0   # the customer-tier sources were seen, and none can write an access row


SOURCE_KEY = ("GET", "/api/editor-sources/admin_support_editor")


def _source_app():
    """A small app on AuditedRoute with routes at the support editor source's template. None of
    them is the production route: each returns the subject it was served."""
    from fastapi import APIRouter, FastAPI
    from fastapi.testclient import TestClient
    from core.audit_route import AuditedRoute

    router = APIRouter(route_class=AuditedRoute)

    @router.get("/editor-sources/admin_support_editor")
    async def source(subject_id: str, review: bool = False):
        return {"subject": subject_id}

    @router.post("/editor-sources/admin_support_editor")
    async def not_a_read(subject_id: str):
        return {"subject": subject_id}

    @router.get("/editor-sources/test_only_unlisted")
    async def unlisted(subject_id: str):
        return {"subject": subject_id}

    @router.get("/editor-sources/test_only_by_template/{thing_id}")
    async def by_template(thing_id: str, subject_id: str):
        return {"subject": subject_id}

    app = FastAPI()
    app.include_router(router, prefix="/api")
    return TestClient(app)


def test_ae5c_the_editor_sources_row_keeps_the_subject_cut_to_64_and_no_other_query_value(monkeypatch):
    other = ("GET", "/api/editor-sources/test_only_unlisted")
    post = ("POST", "/api/editor-sources/admin_support_editor")
    monkeypatch.setattr(ap, "GENERIC_ACCESS_ROWS", frozenset({SOURCE_KEY, other, post}))
    rows = fake_audit_store(monkeypatch)
    c = _source_app()
    path = "/api/editor-sources/admin_support_editor"

    def last(r):
        assert r.status_code == 200, r.text[:160]
        return rows.rows[-1]

    # the subject is the row's resource; `review` and any other key are kept as keys only
    row = last(c.get(path + "?subject_id=st_abc&review=true&note=QUERY-CANARY"))
    assert (row["resource_type"], row["resource_id"]) == ("support_ticket_ref", "st_abc")
    assert row["metadata"]["query_keys"] == ["note", "review", "subject_id"] and row["metadata"]["params"] == {}
    assert "QUERY-CANARY" not in str(row) and "'true'" not in str(row)
    # 65 characters are served and 64 kept, as for a path id
    row = last(c.get(path + "?subject_id=" + "s" * 65))
    assert row["resource_id"] == "s" * 64
    # a repeated key: the row names the value the route was served
    r = c.get(path + "?subject_id=first&subject_id=second")
    assert last(r)["resource_id"] == r.json()["subject"]
    # an empty value names no resource
    row = last(c.get(path + "?subject_id="))
    assert (row.get("resource_type"), row.get("resource_id")) == (None, None)
    # another method on the same path, and a route the table does not name, keep no value
    for method, url in (("POST", path + "?subject_id=POST-CANARY"), ("GET", "/api/editor-sources/test_only_unlisted?subject_id=UNLISTED-CANARY")):
        row = last(c.request(method, url))
        assert (row.get("resource_type"), row.get("resource_id")) == (None, None), method
        assert "CANARY" not in str(row), method
        assert row["metadata"]["query_keys"] == ["subject_id"], method


def test_ae5c2_the_table_is_read_by_the_route_template_not_the_requested_path(monkeypatch):
    """The key is the template the route class serves. On a route with a path parameter the requested
    path differs from the template, so a lookup by the path would find no entry and label nothing."""
    from core import audit_route
    key = ("GET", "/api/editor-sources/test_only_by_template/{thing_id}")
    monkeypatch.setattr(ap, "GENERIC_ACCESS_ROWS", frozenset({key}))
    monkeypatch.setattr(audit_route, "_QUERY_RESOURCES", {key: ("subject_id", "barn")})
    rows = fake_audit_store(monkeypatch)
    r = _source_app().get("/api/editor-sources/test_only_by_template/t-1?subject_id=b-1")
    assert r.status_code == 200, r.text[:160]
    row = rows.rows[-1]
    assert (row["resource_type"], row["resource_id"]) == ("barn", "b-1")
    assert row["metadata"]["params"] == {"thing_id": "t-1"}


def test_ae5d_a_refused_editor_source_row_discloses_no_subject(monkeypatch):
    monkeypatch.setattr(ap, "GENERIC_ACCESS_ROWS", frozenset({SOURCE_KEY}))
    store = _Refusing()
    monkeypatch.setattr(audit, "db", SimpleNamespace(audit_log=store))
    audit.reset_health_for_tests()
    r = _source_app().get("/api/editor-sources/admin_support_editor?subject_id=st_secret&review=true")
    assert r.status_code == 503 and r.json()["detail"]["code"] == "audit_unavailable"
    assert "st_secret" not in r.text and store.attempts == 1
