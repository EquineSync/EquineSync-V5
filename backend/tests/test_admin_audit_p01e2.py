"""P01-E2 (ADM-005 part 2, D-08a): the Founder-approved audit classes, as far as they are implemented.

The Founder classified 77 routes on 18 Oct 2026 (decisions/founder_decisions_2026-10-18/
audit_route_classifications_approved.csv). This file holds core/audit_policy.py to that table
for the classes implemented so far: the 19 portal reads that return per-customer rows or the
audit trail (G1a), the four admin editor sources (G1b), the 11 billing and retention reads and
three configuration reads (G1c), and the 11 admin editor-command receipts (G1d): all 45 of the
table's fail-closed reads. AE-1 checks the policy module against the table. AE-2 and AE-3
exercise the fail-closed reads through the real application on the local database, each against
a record that exists: an access row is acknowledged before the answer leaves, and a store that
does not acknowledge turns the read into a 503 that carries no record content. AE-4 reaches the
route class's fail-open branch with a test-only routine read, and AE-4e with the three
configuration reads. AE-5 holds the tables that label a row by a query value or a path `kind`;
AE-1e the table that labels the receipts by their `request_id`.
"""
from __future__ import annotations

import csv
import re
import sys
import uuid
from pathlib import Path
from types import SimpleNamespace
from typing import Optional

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
BILLING_RETENTION = ("/api/admin/billing/", "/api/admin/retention/")
KYC = "/api/admin/billing/kyc/accounts/{kind}/{account_id}"
RECEIPTS = "/api/editor-commands/admin_"
PRACTICE_FLAG = "PROVIDER_PRACTICE_ACCOUNTS_ENABLED"
# G1e (approved 14 Dec 2026): the seven admin billing reads main added after the 18 Oct table. Six
# return subscriptions, failed billing events, failed emails (their recipients) or free periods, and are
# fail-closed reads; the overview returns counts and totals only, and is a routine read.
G1E_READS = frozenset({
    ("GET", "/api/admin/billing/subscriptions"),
    ("GET", "/api/admin/billing/subscriptions/{subscription_id}"),
    ("GET", "/api/admin/billing/stuck-events"),
    ("GET", "/api/admin/billing/stuck-emails"),
    ("GET", "/api/admin/billing/free-periods"),
    ("GET", "/api/admin/billing/free-periods/{subscription_id}"),
})
G1E_ROUTINE = frozenset({("GET", "/api/admin/billing/overview")})
BARNS = "/api/admin/barns"   # G1f (approved 15 Dec 2026): the barn list by name
G1F_READS = frozenset({("GET", BARNS)})
BARNS_COUNT_ACTION = "admin.portal.read.barns"
FREE_FLAG = "FINANCE_FEATURES"   # the free period reads are served behind FINANCE_FEATURES=free_period


def _table():
    with TABLE.open(encoding="utf-8-sig", newline="") as fh:
        return {(r["method"], r["path"]): r for r in csv.DictReader(fh)}


# ---------------------------------------------------------------------------
# AE-1: the policy module against the approved table.

def test_ae1_the_approved_reads_and_the_implemented_actions_have_their_class_and_no_other_approved_route_has_changed():
    table = _table()
    assert len(table) == 77
    reads = {k for k, r in table.items() if r["approved_audit_class"] == "FAIL_CLOSED_READ"}
    actions = {k for k, r in table.items() if r["approved_audit_class"] == "FAIL_CLOSED_ACTION"}
    routine = {k for k, r in table.items() if r["approved_audit_class"] == "ROUTINE_READ"}
    assert (len(reads), len(actions), len(routine)) == (45, 29, 3)
    # Implemented: every approved fail-closed read: under the portal prefix (G1a), the four admin
    # editor sources (G1b), the billing and retention reads (G1c), and the admin editor-command
    # receipts (G1d), and only those.
    portal_reads = {k for k in reads if k[1].startswith(PORTAL)}
    editor_sources = {k for k in reads if k[1].startswith(EDITOR_SOURCES)}
    billing_retention = {k for k in reads if k[1].startswith(BILLING_RETENTION)}
    receipts = {k for k in reads if k[1].startswith(RECEIPTS)}
    assert (len(portal_reads), len(editor_sources), len(billing_retention), len(receipts)) == (19, 4, 11, 11)
    implemented = portal_reads | editor_sources | billing_retention | receipts
    assert implemented == reads
    assert ap._D08A_FAIL_CLOSED_READS == implemented
    # G1e: six reads the table does not hold are fail-closed reads under their own ruling, in their own set.
    # G1f: the barn list likewise.
    assert not (G1E_READS | G1E_ROUTINE | G1F_READS) & set(table)
    assert ap._G1F_FAIL_CLOSED_READS == G1F_READS
    assert ap._G1E_FAIL_CLOSED_READS == G1E_READS and len(G1E_READS) == 6
    assert ap.GENERIC_ACCESS_ROWS == implemented | G1E_READS | G1F_READS and len(ap.GENERIC_ACCESS_ROWS) == 52
    for k in implemented | G1E_READS | G1F_READS:
        assert ap.classify(*k) == "fail_closed_read", k
    # The table's three routine reads (G1c) are routine reads, with a fail-open access row.
    assert len(routine) == 3 and ap._D08A_ROUTINE_READS == routine
    # G1e: the billing overview is a routine read too, with the same fail-open access row.
    assert ap._G1E_ROUTINE_READS == G1E_ROUTINE and ap.ROUTINE_ACCESS_ROWS == routine | G1E_ROUTINE
    for k in routine | G1E_ROUTINE:
        assert ap.classify(*k) == "routine_read", k
    # Implemented, each with the table's own subtype: the webhook-event note (G2), and the three fee
    # assignments, the two payout-account actions, the payout backfill and the two resyncs (G3),
    # the three support ticket writes with their editor commands (G4), the facility edit and
    # re-enable with their editor commands (G5), the user reactivate with its editor command (G6), the
    # private-recovery key rewrap (G7), and the user approve, reject and request-info with their editor commands
    # (FF-42-R002 (2)).
    done = {("POST", "/api/admin/billing/webhook-events/{admin_ref}/note"): "administrative_mutation",
            ("PUT", "/api/admin/billing/providers/{user_id}/fee-tier"): "financial_configuration",
            ("PUT", "/api/admin/billing/practices/{practice_id}/fee-tier"): "financial_configuration",
            ("PUT", "/api/admin/billing/barns/{barn_id}/platform-fee"): "financial_configuration",
            ("POST", "/api/admin/billing/kyc/accounts/{kind}/{account_id}/review"): "administrative_mutation",
            ("POST", "/api/admin/billing/kyc/accounts/{kind}/{account_id}/override"): "eligibility_override",
            ("POST", "/api/admin/billing/payouts/backfill"): "financial_reconciliation",
            ("POST", "/api/admin/billing/resync"): "financial_reconciliation",
            ("POST", "/api/admin/billing/subscriptions/{subscription_id}/resync"): "financial_reconciliation",
            **{("POST", prefix + name): "administrative_mutation" for name in ("status", "assign", "notes")
               for prefix in ("/api/admin/portal/support/{ticket_ref}/", "/api/editor-commands/admin_support_editor/")},
            ("PATCH", "/api/admin/portal/facilities/{barn_id}"): "administrative_mutation",
            ("POST", "/api/admin/portal/facilities/{barn_id}/reenable"): "access_change",
            ("POST", "/api/editor-commands/admin_facility_editor/edit"): "administrative_mutation",
            ("POST", "/api/editor-commands/admin_facility_status_editor/reenable"): "access_change",
            ("POST", "/api/admin/portal/users/{user_id}/reactivate"): "access_change",
            ("POST", "/api/editor-commands/admin_user_action_editor/reactivate"): "access_change",
            ("POST", "/api/admin/retention/recovery/rewrap"): "cryptographic_custody",
            **{("POST", prefix + name): subtype
               for name, subtype in (("approve", "access_change"), ("reject", "access_change"),
                                     ("request-info", "administrative_mutation"))
               for prefix in ("/api/admin/portal/users/{user_id}/", "/api/editor-commands/admin_user_action_editor/")}}
    # Classed after the table by decision 3 of the 17 Dec 2026 admin plan, with a subtype from the table's own
    # vocabulary: the table has no row for them, and the matrix records each one's class.
    decided_later = {("POST", "/api/admin/billing/kyc/accounts/{kind}/{account_id}/resync"): "financial_reconciliation"}
    assert not (set(decided_later) & set(table))
    assert set(decided_later.values()) <= {t["action_subtype"] for t in table.values()}
    assert ap._D08A_ACTION_SUBTYPE == {**done, **decided_later}
    assert done == {k: table[k]["action_subtype"] for k in done}
    with (ROOT / "docs" / "admin_portal" / "APG-01_PERMISSION_MATRIX_D02_D05.csv").open(
            encoding="utf-8-sig", newline="") as fh:
        cells = {(r["method"], r["path"]): r["d08_audit_class"] for r in csv.DictReader(fh)}
    for k, subtype in decided_later.items():
        assert cells[k] == (f"FAIL_CLOSED_ACTION ({subtype}; decision 3, 17 Dec 2026; added after the D-08a table)"), k
        assert k not in ap.UNRESOLVED, k
    for k, subtype in {**done, **decided_later}.items():
        assert ap.classify(*k) == f"fail_closed_action:{subtype}", k
    # Retired since the table was approved: no handler, so the policy names no class for it.
    retired = {("POST", "/api/seed")}
    assert retired <= actions and not (retired & ap.ALL_CLASSIFIED)
    # Every approved fail-closed action is implemented: the last 6, the user review actions and their editor
    # commands, joined with FF-42-R002 (2) (7 until G7 moved the rewrap).
    waiting = actions - set(done) - retired
    assert waiting == set()
    # P01-E's own classes are untouched and the sets stay disjoint.
    assert ap._ASSIST_READS <= ap.FAIL_CLOSED_READS and len(ap._ASSIST_READS) == 4
    assert not (ap._ASSIST_READS & ap.GENERIC_ACCESS_ROWS)
    assert ap.FAIL_CLOSED_READS == ap._ASSIST_READS | ap.GENERIC_ACCESS_ROWS
    assert not (ap.FAIL_CLOSED_READS & ap.FAIL_CLOSED_ACTIONS) and not (ap.FAIL_CLOSED_READS & ap.ROUTINE_READS)
    assert not (ap.FAIL_CLOSED_READS & ap.UNRESOLVED) and not (ap.ROUTINE_READS & ap.UNRESOLVED)
    assert len(ap.ROUTINE_READS) == 17 and ap.ROUTINE_ACCESS_ROWS < ap.ROUTINE_READS


def test_ae1b_each_fail_closed_read_is_served_by_the_audited_route_class_under_the_policys_own_key(client):
    """The access row is written by the route class, keyed by (method, route template). A read
    registered on a router without that class, or whose template differs from the policy's key
    (a missing prefix, say), would answer with no row and no error. This holds every one of the
    52 fail-closed reads and the four routine reads to both, whether or not a record exists for it.
    (G1e: routes/admin_billing.py serves five of the seven billing reads, and takes the class for them.)"""
    from core.audit_route import AuditedRoute
    served = {}
    for route in client.app.routes:
        for method in getattr(route, "methods", None) or ():
            served.setdefault((method, getattr(route, "path", None)), route)   # the first match is the one served
    for key in sorted(ap.GENERIC_ACCESS_ROWS | ap.ROUTINE_ACCESS_ROWS):
        assert key in served, key
        assert isinstance(served[key], AuditedRoute), key


# The resource each read names on its access row by its one path parameter: six portal reads (the
# other thirteen, the lists and the export, name none) and four billing reads (G1c). The four
# editor sources and the revenue report take no path parameter; their row is labelled by a query
# value (QUERY_RESOURCE below). The KYC account takes two, and is labelled by its `kind` (ae1d).
# The 11 admin receipts take `request_id`, labelled by their template (ae1e). G1e: a subscription
# and a free period (a comped subscription row) name the subscription by its `subscription_id`.
RESOURCE = {
    "/api/admin/portal/users/{user_id}": ("user", "{user_id}"),
    "/api/admin/portal/facilities/{barn_id}": ("barn", "{barn_id}"),
    "/api/admin/portal/horses/{horse_id}/ledger-summary": ("horse", "{horse_id}"),
    "/api/admin/portal/subscriptions/{admin_ref}": ("subscription_ref", "{admin_ref}"),
    "/api/admin/portal/support/{ticket_ref}": ("support_ticket_ref", "{ticket_ref}"),
    "/api/admin/portal/audit-logs/{audit_ref}": ("audit_log_ref", "{audit_ref}"),
    "/api/admin/billing/barns/{barn_id}/platform-fee": ("barn", "{barn_id}"),
    "/api/admin/billing/operations/{operation_id}": ("billing_operation", "{operation_id}"),
    "/api/admin/billing/practices/{practice_id}/fee-tier": ("practice", "{practice_id}"),
    "/api/admin/billing/providers/{user_id}/fee-tier": ("user", "{user_id}"),
    "/api/admin/billing/subscriptions/{subscription_id}": ("subscription", "{subscription_id}"),
    "/api/admin/billing/free-periods/{subscription_id}": ("subscription", "{subscription_id}"),
}


def test_ae1c_every_path_parameter_of_a_route_with_an_access_row_has_a_named_resource_type():
    """The row's resource type comes from a table, by parameter, and the rows are permanent. A
    route added to either set with a parameter the table does not name, or one whose parameter
    would give it another route's label, fails here until its label is stated. One template takes
    two, the KYC account; it is labelled by _KIND_RESOURCES (ae1d), and neither of its parameters
    is in the path table, so that table cannot label it first. No other template may take two.
    The 11 admin receipts take `request_id`, which the path table does not name (other routes use
    it for other things); _TEMPLATE_RESOURCES labels each by its template (ae1e)."""
    from core import audit_route
    named = {}
    for method, template in sorted(ap.GENERIC_ACCESS_ROWS | ap.ROUTINE_ACCESS_ROWS):
        names = re.findall(r"\{([^}:]+)", template)
        if template == KYC:
            assert names == ["kind", "account_id"] and not set(names) & set(audit_route._RESOURCE_TYPES)
            continue
        if (method, template) in audit_route._TEMPLATE_RESOURCES:
            key = audit_route._TEMPLATE_RESOURCES[(method, template)][0]
            assert names == [key] and key not in audit_route._RESOURCE_TYPES, template
            continue
        assert len(names) <= 1, template
        for name in names:
            assert name in audit_route._RESOURCE_TYPES, (template, name)
            named[template] = (audit_route._RESOURCE_TYPES[name], "{%s}" % name)
    assert named == RESOURCE
    assert set(audit_route._RESOURCE_TYPES) == {n.strip("{}") for _, n in RESOURCE.values()}


def test_ae1d_the_kyc_account_is_labelled_by_its_kind_with_the_type_its_own_id_has_on_other_rows():
    """The KYC account read names a users.id or a provider_practices.id, by `kind`. Its row takes
    the type the path table gives that id on every other row (a provider's fee tier is read by
    `user_id`, a practice's by `practice_id`), so a question about one person or practice finds
    both. The table is closed and keyed by method, template and kind; any other kind labels
    nothing. The route itself refuses any other kind before it answers, so that case is held here."""
    from core import audit_route as ar
    assert ar._KIND_RESOURCES == {("GET", KYC, "individual"): ("account_id", "user"),
                                  ("GET", KYC, "practice"): ("account_id", "practice")}
    assert ar._KIND_RESOURCES[("GET", KYC, "individual")][1] == ar._RESOURCE_TYPES["user_id"]
    assert ar._KIND_RESOURCES[("GET", KYC, "practice")][1] == ar._RESOURCE_TYPES["practice_id"]
    assert {(m, t) for m, t, _ in ar._KIND_RESOURCES} == {("GET", KYC)} <= ap.GENERIC_ACCESS_ROWS
    assert ar._kind_resource("GET", KYC, {"kind": "individual", "account_id": "u-1"}) == ("user", "u-1")
    assert ar._kind_resource("get", KYC, {"kind": "individual", "account_id": "u-1"}) == ("user", "u-1")
    assert ar._kind_resource("GET", KYC, {"kind": "practice", "account_id": "p-1"}) == ("practice", "p-1")
    for params in ({"kind": "other", "account_id": "x-1"}, {"kind": "Individual", "account_id": "x-1"},
                   {"kind": "", "account_id": "x-1"}, {"account_id": "x-1"}, {"kind": "individual", "account_id": ""},
                   {"kind": "individual"}):
        assert ar._kind_resource("GET", KYC, params) == (None, None), params
    assert ar._kind_resource("POST", KYC, {"kind": "individual", "account_id": "u-1"}) == (None, None)
    assert ar._kind_resource("GET", KYC + "/review", {"kind": "individual", "account_id": "u-1"}) == (None, None)


def test_ae1e_the_admin_receipts_are_labelled_by_their_template_and_no_other_route_is():
    """G1d (7677952777 on #1952): each admin editor-command receipt names the request it
    acknowledges, as `editor_command_request`, by its `request_id` path value. The mapping is
    scoped to these receipts: the table is keyed by method and exact template and is exactly the
    table's 11 receipt reads; `request_id` is not in the path table, so no other route that takes a
    parameter of that name (an AI draft's receipt, a care checklist's review) is labelled by it."""
    from core import audit_route as ar
    reads = {k for k, r in _table().items() if r["approved_audit_class"] == "FAIL_CLOSED_READ"}
    receipts = {k for k in reads if k[1].startswith(RECEIPTS)}
    assert len(receipts) == 11 and set(ar._TEMPLATE_RESOURCES) == receipts <= ap.GENERIC_ACCESS_ROWS
    assert set(ar._TEMPLATE_RESOURCES.values()) == {("request_id", "editor_command_request")}
    assert "request_id" not in ar._RESOURCE_TYPES
    assert all(t.endswith("/{request_id}") for _, t in receipts)
    one = "/api/editor-commands/admin_user_action_editor/suspend/{request_id}"
    assert ar._template_resource("GET", one, {"request_id": "r-1"}) == ("editor_command_request", "r-1")
    assert ar._template_resource("get", one, {"request_id": "r-1"}) == ("editor_command_request", "r-1")
    for params in ({"request_id": ""}, {}, {"id": "r-1"}):
        assert ar._template_resource("GET", one, params) == (None, None), params
    assert ar._template_resource("POST", one, {"request_id": "r-1"}) == (None, None)
    assert ar._template_resource("GET", "/api/editor-commands/admin_user_action_editor/suspend", {"request_id": "r-1"}) == (None, None)
    # Every route the application mounts with a request_id path value (other editors' receipts, AI and
    # billing create-receipts, checklist reviews): only the eleven admin receipts take the label.
    from server import app
    real = {(m, r.path) for r in app.routes for m in (getattr(r, "methods", None) or ()) if "{request_id}" in r.path}
    labelled = {k for k in real if ar._template_resource(k[0], k[1], {"request_id": "r-1"}) != (None, None)}
    assert labelled == receipts, sorted(labelled ^ receipts)
    assert len(real - receipts) > 100, len(real - receipts)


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
    # G1c: a provider (its fee tier and KYC account), a practice, and a money-operation receipt
    provider = uuid.uuid4().hex
    db.users.insert_one({"id": provider, "email": f"p01e2-prov-{provider[:8]}@example.com", "role": "farrier",
                         "full_name": "P01-E2 Provider", "account_status": "active"})
    practice = uuid.uuid4().hex
    db.provider_practices.insert_one({"id": practice, "name": "P01-E2 practice", "legal_name": "P01-E2 practice LLC",
                                      "category": "veterinary"})
    operation = f"op-p01e2-{uuid.uuid4().hex[:12]}"
    db.admin_operations.insert_one({"_id": operation, "action": "admin.billing.credit", "state": "succeeded",
                                    "lease_version": 1, "created_at": now})
    # G1d: one receipt per admin editor command, all under one request id (a receipt is keyed by its
    # actor, barn, adapter, action and request id). Each is the claim row the command writes before
    # its effect, the state its receipt is read in until the effect is proven (core/editor_commands).
    target_user = uuid.uuid4().hex
    db.users.insert_one({"id": target_user, "email": f"p01e2-target-{target_user[:8]}@example.com", "role": "owner",
                         "barn_id": barn, "full_name": "P01-E2 Target", "account_status": "active"})
    request_id = f"g1d-{uuid.uuid4().hex[:16]}"
    _pending_receipts(db, db.users.find_one({"id": uid}), request_id,
                      {"facility": barn, "support": f"st_{ticket_oid}", "user": target_user})
    # G1e: a free period, written as POST /api/admin/billing/free-periods writes it (comp_row, then its end)
    from core import comped_plans, free_periods
    free_barn = uuid.uuid4().hex
    db.barns.insert_one({"id": free_barn, "name": "P01-E2 free period barn", "created_by": uid, "created_at": now})
    comp = comped_plans.comp_row(barn_id=free_barn, owner_user_id=uid, tier="starter_barn", snapshot={},
                                 admin={"id": uid, "platform_role": "super_admin"}, reason="P01-E2 free period", now=now)
    comp.update({free_periods.FIELD: "2027-03-01T17:00:00.000000+00:00",
                 "current_period_end": "2027-03-01T17:00:00.000000+00:00"})
    db.subscriptions.insert_one(dict(comp))
    return {"{user_id}": uid, "{barn_id}": barn, "{horse_id}": horse, "{admin_ref}": f"as_{sub_oid}",
            "{ticket_ref}": f"st_{ticket_oid}", "{audit_ref}": f"al_{audit_oid}",
            "{provider_id}": provider, "{practice_id}": practice, "{operation_id}": operation,
            "{request_id}": request_id, "{subscription_id}": sub, "{free_period_id}": comp["id"]}


# The record each admin command names in its context, by adapter, as its preflight requires it.
_RECORD_ID = {("admin_support_editor", "notes"): "note", ("admin_support_editor", "assign"): "assignment",
              ("admin_support_editor", "status"): "status"}


def _pending_receipts(db, user: dict, request_id: str, subjects: dict) -> None:
    """Write, for each of the 11 receipt templates, the receipt row its command writes when it claims
    the request (core/editor_commands.register_editor_command: identity, context, fingerprint,
    base version, `pending`). Its receipt then answers 200 with the pending state: the command's
    reconcile finds no proof of an effect on the target, so the row is left as it is."""
    from datetime import datetime, timezone
    from core.editor_commands import COLLECTION, identity, version
    from core.recovery_admin_editors import SOURCE_VERSION
    for _, template in sorted(k for k in ap.GENERIC_ACCESS_ROWS if k[1].startswith(RECEIPTS)):
        adapter, action = template.split("/")[3:5]
        subject = subjects["facility" if adapter.startswith("admin_facility_") else
                           "support" if adapter == "admin_support_editor" else "user"]
        record = _RECORD_ID.get((adapter, action), None if adapter == "admin_facility_editor" else action)
        context = {"adapter": adapter, "subject_id": subject, "record_id": record, "source_version": SOURCE_VERSION}
        base = "p01e2-base-version"
        db[COLLECTION].insert_one({
            **identity(user, adapter, action, request_id), "context": context,
            "fingerprint": version({"context": context, "data": {}, "base_version": base}),
            "base_version": base, "state": "pending", "started_at": datetime.now(timezone.utc).isoformat()})


# G1b, G1c: each admin editor source names its record by its `subject_id` query value, and the
# revenue report its barn by `barn_id`; the row keeps that value as its resource, by this type, and
# no other query value. (query key, type, the id it is read with)
QUERY_RESOURCE = {
    "/api/editor-sources/admin_facility_editor": ("subject_id", "barn", "{barn_id}"),
    "/api/editor-sources/admin_facility_status_editor": ("subject_id", "barn", "{barn_id}"),
    "/api/editor-sources/admin_support_editor": ("subject_id", "support_ticket_ref", "{ticket_ref}"),
    "/api/editor-sources/admin_user_action_editor": ("subject_id", "user", "{user_id}"),
    "/api/admin/billing/barn-platform-fee/revenue": ("barn_id", "barn", "{barn_id}"),
}

# A parameter read with another record than the one its name gives in `ids`: the provider fee tier
# and the KYC account are read for a provider, not for the administrator `{user_id}` names. A value
# that is not a key of `ids` is used as it is.
READ_AS = {
    "/api/admin/billing/providers/{user_id}/fee-tier": {"{user_id}": "{provider_id}"},
    KYC: {"{kind}": "individual", "{account_id}": "{provider_id}"},
    "/api/admin/billing/free-periods/{subscription_id}": {"{subscription_id}": "{free_period_id}"},
}


def _path_ids(template: str, ids: dict) -> dict:
    """The value each `{parameter}` of the template is read with."""
    alias = READ_AS.get(template, {})
    out = {}
    for name in re.findall(r"\{[^}:]+\}", template):
        value = alias.get(name, name)
        out[name] = ids.get(value, value)
    return out


def _expected_resource(template: str, ids: dict) -> tuple:
    if template in RESOURCE:
        kind, name = RESOURCE[template]
        return kind, _path_ids(template, ids)[name]
    if template == KYC:   # read as `individual` (READ_AS): a provider's users.id, typed as a user_id is
        return "user", ids["{provider_id}"]
    if template.startswith(RECEIPTS):   # G1d: the request the receipt acknowledges
        return "editor_command_request", ids["{request_id}"]
    if template in QUERY_RESOURCE:
        _, kind, name = QUERY_RESOURCE[template]
        return kind, ids[name]
    return None, None


def _url(template: str, ids: dict) -> str:
    out = template
    for name, value in _path_ids(template, ids).items():
        out = out.replace(name, value)
    assert "{" not in out, out
    if out.endswith("/reports/export.csv"):
        out += "?type=facilities"  # the export requires its report type
    if template in QUERY_RESOURCE:
        key, _, name = QUERY_RESOURCE[template]
        out += f"?{key}=" + ids[name]
    return out


@pytest.fixture
def actor(client, isolated_app_database):
    uid, barn, headers = _super_admin(isolated_app_database)
    ids = _records(client, isolated_app_database, uid, barn, headers)
    return SimpleNamespace(db=isolated_app_database, client=client, uid=uid, barn=barn, headers=headers, ids=ids)


def _access_rows(db, template: str):
    return list(db.audit_log.find({"action": ACCESS_ACTION, "metadata.route": f"GET {template}"}))


def test_ae2_every_fail_closed_read_writes_an_acknowledged_access_row_before_it_answers(actor, monkeypatch):
    """On the local store every one of the 52, read against a record that exists, answers 200 and
    leaves exactly one `admin.read.access` row, filed with the platform, holding the route, the
    path ids, the query keys and their number, and nothing else; a read of one record names it by
    the path table's type, by the one query value QUERY_RESOURCE names, (the KYC account) by its kind,
    or (a receipt) by its request id. A read of a record that does not exist answers 404 and leaves
    none."""
    monkeypatch.setenv(PRACTICE_FLAG, "true")   # the practice fee tier is served behind its switch
    monkeypatch.setenv(FREE_FLAG, "free_period")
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
        want = {n.strip("{}"): v for n, v in _path_ids(template, actor.ids).items()}
        assert row["metadata"]["params"] == want, template
        assert (row.get("resource_type"), row.get("resource_id")) == _expected_resource(template, actor.ids), template
        if template in QUERY_RESOURCE:   # the key is kept, and its value only as the resource
            assert row["metadata"]["query_keys"] == [QUERY_RESOURCE[template][0]], template
            assert row["metadata"]["params"] == {}, template
        if template.startswith(RECEIPTS):   # the receipt answered is the pending one written for it
            assert r.json()["state"] == "pending" and r.json()["request_id"] == actor.ids["{request_id}"], template
    # the export's row names its query key and not the value
    export = _access_rows(actor.db, "/api/admin/portal/reports/export.csv")[-1]
    assert export["metadata"]["query_keys"] == ["type"] and "facilities" not in str(export["metadata"])
    # a record that does not exist: 404 and no row
    before = len(_access_rows(actor.db, "/api/admin/portal/users/{user_id}"))
    assert actor.client.get("/api/admin/portal/users/p01e2-none", headers=actor.headers).status_code == 404
    assert len(_access_rows(actor.db, "/api/admin/portal/users/{user_id}")) == before


def test_ae3_a_store_that_does_not_acknowledge_turns_every_fail_closed_read_into_a_503_with_nothing_disclosed(actor, monkeypatch):
    """Every one of the 52, read against a record that exists, is refused with a 503 that carries
    none of the record: the body is the refusal alone. (A record that does not exist still answers
    404 while the store is down, so the two statuses do tell whether an id exists.)"""
    monkeypatch.setenv(PRACTICE_FLAG, "true")   # the practice fee tier is served behind its switch
    monkeypatch.setenv(FREE_FLAG, "free_period")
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
    assert store.actions.count(ACCESS_ACTION) == len(ap.GENERIC_ACCESS_ROWS) == 52
    # The refusal is visible on the health indication (process-local, P01-E).
    h = audit.health()
    assert h["failures_in_window"] >= 52 and h["degraded"] is True
    assert actor.client.get("/api/admin/portal/users/p01e2-none", headers=actor.headers).status_code == 404
    assert store.actions.count(ACCESS_ACTION) == 52   # the 404 tried no access row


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
    """The route class refuses only the routes in GENERIC_ACCESS_ROWS: a P01-E routine read on the
    same router (not one of the three D-08a routine reads, AE-4e) answers, writes no access row,
    and its own lost row is counted."""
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
    # the branch's production routes are the table's three routine reads (G1c) and the G1e billing
    # overview (AE-4e); a test-only
    # route stands in for them here, so the class is held apart from the handlers
    assert ap._D08A_ROUTINE_READS == {k for k, r in _table().items() if r["approved_audit_class"] == "ROUTINE_READ"}
    monkeypatch.setattr(ap, "ROUTINE_ACCESS_ROWS", frozenset({ROUTINE_KEY}))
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
    monkeypatch.setattr(ap, "ROUTINE_ACCESS_ROWS", frozenset({ROUTINE_KEY}))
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
    monkeypatch.setattr(ap, "ROUTINE_ACCESS_ROWS", frozenset({("GET", "/api/test-only/routine-user/{user_id}")}))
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


# G1c: the table's three routine reads, through the real application.
ROUTINE_PATHS = ("/api/admin/billing/barn-platform-fee", "/api/admin/billing/fee-tiers", "/api/admin/retention/policy",
                 "/api/admin/billing/overview")   # G1e: counts and totals, no record


def test_ae4e_each_configuration_read_leaves_a_fail_open_access_row_and_still_answers_when_the_store_refuses(actor, monkeypatch):
    """The three D-08a routine reads return platform configuration and no customer record, and the
    billing overview (G1e) returns counts and totals and no record either. On a
    working store each leaves one access row with `required` false and no resource. When the store
    refuses, each answers 200 with the same body, its one attempted row is lost and counted, and
    nothing else was tried."""
    assert {("GET", path) for path in ROUTINE_PATHS} == ap.ROUTINE_ACCESS_ROWS
    bodies = {}
    for path in ROUTINE_PATHS:
        r = actor.client.get(path, headers=actor.headers)
        assert r.status_code == 200, (path, r.text[:160])
        bodies[path] = r.json()
        rows = _access_rows(actor.db, path)
        assert len(rows) == 1, path
        row = rows[0]
        assert row["actor_user_id"] == actor.uid and row["outcome"] == "success", path
        assert row["barn_id"] == audit.PLATFORM_AUDIT_BARN_ID, path
        assert (row.get("resource_type"), row.get("resource_id")) == (None, None), path
        assert row["metadata"] == {"route": f"GET {path}", "params": {}, "query_keys": [],
                                   "query_keys_total": 0, "required": False}, path
    store = _Refusing()
    monkeypatch.setattr(audit, "db", SimpleNamespace(audit_log=store))
    audit.reset_health_for_tests()
    for path in ROUTINE_PATHS:
        r = actor.client.get(path, headers=actor.headers)
        assert r.status_code == 200 and r.json() == bodies[path], (path, r.status_code, r.text[:160])
    assert store.actions == [ACCESS_ACTION] * 4
    h = audit.health()
    assert h["degraded"] is True and h["failures_in_window"] == 4


# G1c counterparts of #1970's two cases (93a8b639): the fee defaults answer during an outage, and the
# revenue report is withheld. Under the G1c ruling on #1952 the revenue row names its barn.
def test_g1c_barn_fee_defaults_remain_available_and_report_audit_outage(actor, monkeypatch):
    path = "/api/admin/billing/barn-platform-fee"
    healthy = actor.client.get(path, headers=actor.headers)
    assert healthy.status_code == 200
    policy = healthy.json()
    assert policy["default"]["source"] == "platform_default"
    assert policy["default"]["mode"] == "default"
    assert policy["preview"]
    rows = _access_rows(actor.db, path)

    store = _Refusing()
    monkeypatch.setattr(audit, "db", SimpleNamespace(audit_log=store))
    audit.reset_health_for_tests()
    degraded = actor.client.get(path, headers=actor.headers)
    assert degraded.status_code == 200
    assert degraded.json() == policy
    assert store.actions == [ACCESS_ACTION]
    health = audit.health()
    assert health["degraded"] and health["failures_in_window"] == 1

    assert len(rows) == 1
    row = rows[0]
    assert row["actor_user_id"] == actor.uid and row["barn_id"] == audit.PLATFORM_AUDIT_BARN_ID
    assert row["outcome"] == "success"
    assert (row.get("resource_type"), row.get("resource_id")) == (None, None)
    assert row["metadata"] == {"route": f"GET {path}", "params": {}, "query_keys": [],
                               "query_keys_total": 0, "required": False}
    assert actor.barn not in str(row)


def test_g1c_revenue_is_withheld_on_audit_outage_and_its_row_names_the_barn_alone(actor, monkeypatch):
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
    assert len(rows) == 1
    row = rows[0]
    assert row["actor_user_id"] == actor.uid and row["barn_id"] == audit.PLATFORM_AUDIT_BARN_ID
    assert row["outcome"] == "success"
    assert (row["resource_type"], row["resource_id"]) == ("barn", actor.barn)
    assert row["metadata"] == {"route": f"GET {path}", "params": {}, "query_keys": ["barn_id"],
                               "query_keys_total": 1, "required": True}

    # a second query key on the report is kept as its key alone (rows are picked by content: the
    # audit_log index on (action, ts desc) serves them newest first)
    r = actor.client.get(path, headers=actor.headers, params={"barn_id": actor.barn, "note": "QUERY-CANARY"})
    assert r.status_code == 200
    rows = _access_rows(actor.db, path)
    assert len(rows) == 2
    [row] = [x for x in rows if x["metadata"]["query_keys"] == ["barn_id", "note"]]
    assert (row["resource_type"], row["resource_id"]) == ("barn", actor.barn)
    assert row["metadata"]["query_keys_total"] == 2 and "QUERY-CANARY" not in str(row)
    # the report across every barn names no barn
    r = actor.client.get(path, headers=actor.headers)
    assert r.status_code == 200 and r.json()["barn_id"] is None
    rows = _access_rows(actor.db, path)
    assert len(rows) == 3
    [row] = [x for x in rows if x["metadata"]["query_keys"] == []]
    assert (row.get("resource_type"), row.get("resource_id")) == (None, None)
    assert row["metadata"]["params"] == {}

    store = _Refusing()
    monkeypatch.setattr(audit, "db", SimpleNamespace(audit_log=store))
    audit.reset_health_for_tests()
    withheld = actor.client.get(path, headers=actor.headers, params=params)
    assert withheld.status_code == 503
    assert withheld.json() == {"detail": audit.AuditUnavailable(ACCESS_ACTION).detail}
    assert store.actions == [ACCESS_ACTION]
    assert actor.barn not in withheld.text


def test_g1c_list_filters_keep_their_keys_and_not_their_values(actor):
    """A list filtered to one provider's or one practice's rows is still a list: its row keeps the
    filter keys, names no record, and holds none of the filter values (QUERY_KEYS_ONLY)."""
    path = "/api/admin/billing/provider-invoices"
    params = {"practice_id": "PRACTICE-CANARY", "provider_user_id": "PROVIDER-CANARY"}
    r = actor.client.get(path, headers=actor.headers, params=params)
    assert r.status_code == 200, r.text[:160]
    [row] = _access_rows(actor.db, path)
    assert (row.get("resource_type"), row.get("resource_id")) == (None, None)
    assert row["metadata"]["query_keys"] == ["practice_id", "provider_user_id"] and row["metadata"]["params"] == {}
    assert "CANARY" not in str(row)


def test_g1c_kyc_rows_name_the_record_the_fee_tier_rows_name_and_a_refused_kind_leaves_none(actor, monkeypatch):
    """A KYC account read and the fee-tier read of the same provider, or of the same practice, leave
    rows that name the same record by the same type, so one question finds both. A kind the route
    does not serve is refused before it answers and leaves no row: an unknown kind, and the practice
    kind with its switch off."""
    monkeypatch.setenv(PRACTICE_FLAG, "true")
    provider, practice = actor.ids["{provider_id}"], actor.ids["{practice_id}"]
    for kind, account, tier_url, tier_template, expected in (
        ("individual", provider, f"/api/admin/billing/providers/{provider}/fee-tier",
         "/api/admin/billing/providers/{user_id}/fee-tier", ("user", provider)),
        ("practice", practice, f"/api/admin/billing/practices/{practice}/fee-tier",
         "/api/admin/billing/practices/{practice_id}/fee-tier", ("practice", practice)),
    ):
        r = actor.client.get(f"/api/admin/billing/kyc/accounts/{kind}/{account}", headers=actor.headers)
        assert r.status_code == 200, (kind, r.text[:160])
        assert actor.client.get(tier_url, headers=actor.headers).status_code == 200, kind
        # picked by content: the audit_log index on (action, ts desc) serves rows newest first
        [kyc_row] = [x for x in _access_rows(actor.db, KYC) if x["metadata"]["params"].get("kind") == kind]
        [tier_row] = _access_rows(actor.db, tier_template)
        assert (kyc_row["resource_type"], kyc_row["resource_id"]) == expected, kind
        assert (tier_row["resource_type"], tier_row["resource_id"]) == expected, kind
        assert kyc_row["metadata"]["params"] == {"kind": kind, "account_id": account}, kind
    before = len(_access_rows(actor.db, KYC))
    other = actor.client.get(f"/api/admin/billing/kyc/accounts/other/{provider}", headers=actor.headers)
    assert other.status_code == 404, other.text[:160]
    monkeypatch.delenv(PRACTICE_FLAG)
    off = actor.client.get(f"/api/admin/billing/kyc/accounts/practice/{practice}", headers=actor.headers)
    assert off.status_code == 404, off.text[:160]
    assert len(_access_rows(actor.db, KYC)) == before


# ---------------------------------------------------------------------------
# G1d: an admin editor-command receipt, end to end through a real command.

def test_g1d_a_completed_receipt_is_withheld_on_audit_outage_and_its_row_names_the_request_alone(actor, monkeypatch):
    """G1d through a real command: a support note is added through the admin support editor, and its
    receipt, completed, is read. With a working store the receipt answers and its row names the
    request (`editor_command_request`, the request id) and holds none of the note. With the store
    down the receipt is withheld: a 503 with neither the request id nor the note, one attempt, and the
    stored receipt left as it was. An unknown request id answers 404 either way and writes nothing."""
    from core.editor_commands import COLLECTION
    ticket = actor.ids["{ticket_ref}"]
    src = actor.client.get("/api/editor-sources/admin_support_editor", params={"subject_id": ticket}, headers=actor.headers)
    assert src.status_code == 200, src.text[:200]
    request_id = f"g1d-note-{uuid.uuid4().hex[:12]}"
    body = {"request_id": request_id, "base_version": src.json()["source_version"],
            "context": {"subject_id": ticket, "record_id": "note", "source_version": "everyday-editor:v1"},
            "data": {"body": "G1D-PRIVATE-NOTE"}}
    made = actor.client.post("/api/editor-commands/admin_support_editor/notes", json=body, headers=actor.headers)
    assert made.status_code == 200, made.text[:200]
    template = "/api/editor-commands/admin_support_editor/notes/{request_id}"
    url = "/api/editor-commands/admin_support_editor/notes/"
    before = len(_access_rows(actor.db, template))
    r = actor.client.get(url + request_id, headers=actor.headers)
    assert r.status_code == 200 and r.json()["state"] == "completed", r.text[:200]
    assert "G1D-PRIVATE-NOTE" not in r.text
    rows = _access_rows(actor.db, template)
    assert len(rows) == before + 1
    [row] = [x for x in rows if x["metadata"]["params"] == {"request_id": request_id}]
    assert (row["resource_type"], row["resource_id"]) == ("editor_command_request", request_id)
    assert row["metadata"] == {"route": f"GET {template}", "params": {"request_id": request_id},
                               "query_keys": [], "query_keys_total": 0, "required": True}
    assert "G1D-PRIVATE-NOTE" not in str(row)
    # unknown request id: 404, no row
    assert actor.client.get(url + "g1d-unknown-request", headers=actor.headers).status_code == 404
    assert len(_access_rows(actor.db, template)) == before + 1
    stored = actor.db[COLLECTION].find_one({"request_id": request_id, "action": "notes"})
    # the store refuses: the receipt is withheld, and the unknown id still answers 404 with no attempt
    store = _Refusing()
    monkeypatch.setattr(audit, "db", SimpleNamespace(audit_log=store))
    r = actor.client.get(url + request_id, headers=actor.headers)
    assert r.status_code == 503 and r.json()["detail"]["code"] == "audit_unavailable", r.text[:200]
    assert request_id not in r.text and "G1D-PRIVATE-NOTE" not in r.text and store.attempts == 1
    assert actor.client.get(url + "g1d-unknown-request", headers=actor.headers).status_code == 404
    assert store.attempts == 1
    assert actor.db[COLLECTION].find_one({"request_id": request_id, "action": "notes"}) == stored


# ---------------------------------------------------------------------------
# G1e: the admin billing reads main added after the 18 Oct table.

def test_g1e_the_permission_matrix_records_each_billing_read_by_the_class_the_policy_gives_it():
    """The matrix's audit class for each of the seven is the one classify() returns, and none of
    them is still recorded as waiting or as outside the audit wiring."""
    matrix = ROOT / "docs" / "admin_portal" / "APG-01_PERMISSION_MATRIX_D02_D05.csv"
    with matrix.open(encoding="utf-8-sig", newline="") as fh:
        cells = {(r["method"], r["path"]): r["d08_audit_class"] for r in csv.DictReader(fh)}
    word = {"fail_closed_read": "FAIL_CLOSED_READ", "routine_read": "ROUTINE_READ"}
    for key in sorted(G1E_READS | G1E_ROUTINE):
        cell = cells[key]
        assert cell.startswith(word[ap.classify(*key)] + " (G1e"), (key, cell)
        assert "UNRESOLVED" not in cell and "F-PM-4" not in cell, (key, cell)


def test_g1e_the_billing_reads_withhold_what_they_return_on_audit_outage_and_the_overview_still_answers(actor, monkeypatch):
    """A failed billing event and a failed email (its recipient) are listed, a subscription list is
    searched by an owner's email, and a free period is read. On a working store each answers, and its
    row names the subscription it opened or, for a list, none, and holds none of the search text. With
    the store refusing, each of the six answers 503 with none of what it would have returned, after
    one attempt each; the overview still answers, and its lost row is counted. With the free period
    switch off, the free period reads answer 404 and write no row."""
    from routes.admin_billing import RETRY_STATUSES, PERMANENT_FAIL_STATUS
    monkeypatch.setenv(FREE_FLAG, "free_period")
    tag = uuid.uuid4().hex[:12]
    event_id = f"evt_g1e_{tag}"
    recipient = f"g1e-recipient-{tag}@example.com"
    actor.db.billing_events.insert_one({"event_id": event_id, "processing_status": RETRY_STATUSES[0],
                                        "updated_at": "2026-01-01T00:00:00+00:00"})
    actor.db.subscription_email_log.insert_one({"status": PERMANENT_FAIL_STATUS, "recipient_email": recipient,
                                                "subscription_id": actor.ids["{subscription_id}"],
                                                "updated_at": "2026-12-01T00:00:00+00:00"})
    owner_email = actor.db.users.find_one({"id": actor.uid})["email"]
    free_period = actor.ids["{free_period_id}"]
    reads = {
        "/api/admin/billing/stuck-events": ("", event_id, None),
        "/api/admin/billing/stuck-emails": ("", recipient, None),
        "/api/admin/billing/subscriptions": (f"?status=active&q={owner_email}", actor.ids["{subscription_id}"], None),
        "/api/admin/billing/subscriptions/{subscription_id}": ("", owner_email, actor.ids["{subscription_id}"]),
        "/api/admin/billing/free-periods": ("", free_period, None),
        "/api/admin/billing/free-periods/{subscription_id}": ("", free_period, free_period),
    }
    assert {("GET", t) for t in reads} == ap._G1E_FAIL_CLOSED_READS
    urls = {t: t.replace("{subscription_id}", rid or "") + query for t, (query, _, rid) in reads.items()}
    for template, (query, shown, rid) in reads.items():
        r = actor.client.get(urls[template], headers=actor.headers)
        assert r.status_code == 200 and shown in r.text, (template, r.status_code, r.text[:200])
        [row] = _access_rows(actor.db, template)
        assert (row.get("resource_type"), row.get("resource_id")) == (("subscription", rid) if rid else (None, None)), template
        assert row["metadata"]["required"] is True, template
    searched = _access_rows(actor.db, "/api/admin/billing/subscriptions")[0]
    assert searched["metadata"]["query_keys"] == ["q", "status"] and searched["metadata"]["params"] == {}
    # the search text is not kept (the owner searched for is the acting admin here, so the row's own
    # actor_email holds that address; every other field must not)
    assert owner_email not in str({k: v for k, v in searched.items() if k != "actor_email"})
    overview = actor.client.get("/api/admin/billing/overview", headers=actor.headers)
    assert overview.status_code == 200, overview.text[:160]
    [orow] = _access_rows(actor.db, "/api/admin/billing/overview")
    assert orow["metadata"]["required"] is False and (orow.get("resource_type"), orow.get("resource_id")) == (None, None)

    store = _Refusing()
    monkeypatch.setattr(audit, "db", SimpleNamespace(audit_log=store))
    audit.reset_health_for_tests()
    for template, (query, shown, rid) in reads.items():
        r = actor.client.get(urls[template], headers=actor.headers)
        assert r.status_code == 503 and r.json()["detail"]["code"] == "audit_unavailable", (template, r.text[:200])
        for value in (shown, event_id, recipient, owner_email, free_period, actor.ids["{subscription_id}"]):
            assert value not in r.text, (template, value)
    assert store.actions == [ACCESS_ACTION] * 6
    r = actor.client.get("/api/admin/billing/overview", headers=actor.headers)
    assert r.status_code == 200 and r.json() == overview.json(), r.text[:160]
    assert store.actions == [ACCESS_ACTION] * 7 and audit.health()["failures_in_window"] == 7

    monkeypatch.delenv(FREE_FLAG)
    for template in ("/api/admin/billing/free-periods", "/api/admin/billing/free-periods/{subscription_id}"):
        assert actor.client.get(urls[template], headers=actor.headers).status_code == 404, template
    assert store.actions == [ACCESS_ACTION] * 7   # a read that does not answer tries no row


# ---------------------------------------------------------------------------
# G1f: the barn list by name.

class _Store:
    """An audit store that keeps every row but those of the actions it refuses."""
    def __init__(self, *refused):
        self.refused, self.rows, self.tried = set(refused), [], []

    async def insert_one(self, doc):
        self.tried.append(doc["action"])
        if doc["action"] in self.refused:
            raise RuntimeError("audit store unavailable (injected)")
        self.rows.append(doc)
        return SimpleNamespace(inserted_id=doc.get("id"), acknowledged=True)


def _two_barns(actor) -> tuple:
    tag = uuid.uuid4().hex[:12]
    barns = [{"id": f"g1f-id-{tag}-{n}", "name": f"G1F {tag} stable {n}"} for n in (1, 2)]
    actor.db.barns.insert_many([dict(b) for b in barns])
    return tag, barns


def test_g1f_the_permission_matrix_records_the_barn_list_as_the_fail_closed_read_the_policy_makes_it():
    matrix = ROOT / "docs" / "admin_portal" / "APG-01_PERMISSION_MATRIX_D02_D05.csv"
    with matrix.open(encoding="utf-8-sig", newline="") as fh:
        [cell] = [r["d08_audit_class"] for r in csv.DictReader(fh) if (r["method"], r["path"]) == ("GET", BARNS)]
    assert ap.classify("GET", BARNS) == "fail_closed_read" and cell.startswith("FAIL_CLOSED_READ (G1f")
    assert "unresolved" not in cell.lower() and "F-PM-4" not in cell


def test_g1f_the_barn_list_leaves_its_access_row_and_a_count_that_names_no_barn(actor):
    """Two rows, both filed with the platform: the required access row, and one with the number returned and
    whether a search was used. Neither holds a name, an id or the search text. The count row stays out of the
    dashboard feed, as the access row does."""
    tag, barns = _two_barns(actor)
    r = actor.client.get(f"{BARNS}?q={tag}", headers=actor.headers)
    assert r.status_code == 200 and r.json() == {"items": barns}, r.text[:200]
    [access] = _access_rows(actor.db, BARNS)
    [count] = list(actor.db.audit_log.find({"action": BARNS_COUNT_ACTION}))
    assert access["metadata"]["required"] is True and access["metadata"]["query_keys"] == ["q"]
    assert count["metadata"] == {"count": 2, "searched": True}
    assert (count["resource_type"], count["resource_id"]) == ("admin_portal", "barns")
    for row in (access, count):
        assert row["actor_user_id"] == actor.uid and row["barn_id"] == audit.PLATFORM_AUDIT_BARN_ID
        assert tag not in str(row)
    everything = actor.client.get(f"{BARNS}?q=%20", headers=actor.headers).json()["items"]
    last = list(actor.db.audit_log.find({"action": BARNS_COUNT_ACTION}).sort("ts", 1))[-1]
    assert last["metadata"] == {"count": len(everything), "searched": False}   # a blank search is no search
    feed = actor.client.get("/api/admin/portal/activity?limit=100", headers=actor.headers).json()
    assert BARNS_COUNT_ACTION not in {i["action"] for i in feed["items"]}


def test_g1f_no_barn_name_leaves_without_the_access_row(actor, monkeypatch):
    """The access row alone is refused: 503, and none of what the list would have returned. The count row is
    written first, so it stays, and it still names nothing: a count without its access row is a list that was
    read but not sent (as for the portal's facilities list)."""
    tag, barns = _two_barns(actor)
    store = _Store(ACCESS_ACTION)
    monkeypatch.setattr(audit, "db", SimpleNamespace(audit_log=store))
    r = actor.client.get(f"{BARNS}?q={tag}", headers=actor.headers)
    assert r.status_code == 503 and r.json()["detail"]["code"] == "audit_unavailable", r.text[:200]
    assert set(r.json()) == {"detail"} and tag not in r.text
    assert store.tried.count(ACCESS_ACTION) == 1
    assert [row["action"] for row in store.rows] == [BARNS_COUNT_ACTION] and tag not in str(store.rows)


def test_g1f_a_lost_count_row_does_not_refuse_the_list_and_is_counted(actor, monkeypatch):
    tag, barns = _two_barns(actor)
    store = _Store(BARNS_COUNT_ACTION)
    monkeypatch.setattr(audit, "db", SimpleNamespace(audit_log=store))
    audit.reset_health_for_tests()
    r = actor.client.get(f"{BARNS}?q={tag}", headers=actor.headers)
    assert r.status_code == 200 and r.json() == {"items": barns}, r.text[:200]
    assert [row["action"] for row in store.rows] == [ACCESS_ACTION]
    assert store.tried.count(BARNS_COUNT_ACTION) == 1 and audit.health()["failures_in_window"] == 1


# ---------------------------------------------------------------------------
# AE-5 (G1b): the four admin editor sources name their record by a query value. The row keeps
# that one value, by a closed table keyed by method and route template, and nothing else.

# The query parameters named like a record id that ae5b holds to a label or a stated reason.
RECORD_ID_QUERY_NAMES = frozenset({"barn_id", "user_id", "practice_id", "provider_user_id", "subject_id"})

# Such query parameters, on routes that can write an access row, kept as their key alone on purpose.
# Each entry needs its reason. A list filtered to one record's rows is still a list: its row names the
# list read and that it was filtered. An editor source's `subject_id` is the record it opens, so one
# kept as a key alone must be on a route that writes no access row (ae5b).
_LIST_FILTER = ("A list filter: the row names the list that was read and keeps the filter's key, not its value; "
                "the list is not one record opened.")
QUERY_KEYS_ONLY = {
    ("GET", "/api/admin/portal/users", "barn_id"): _LIST_FILTER,
    ("GET", "/api/admin/portal/horses", "barn_id"): _LIST_FILTER,
    ("GET", "/api/admin/portal/subscriptions", "barn_id"): _LIST_FILTER,
    ("GET", "/api/admin/portal/billing-events", "barn_id"): _LIST_FILTER,
    ("GET", "/api/admin/portal/payments", "barn_id"): _LIST_FILTER,
    ("GET", "/api/admin/portal/support", "barn_id"): _LIST_FILTER,
    ("GET", "/api/admin/billing/provider-invoices", "practice_id"): _LIST_FILTER,
    ("GET", "/api/admin/billing/provider-invoices", "provider_user_id"): _LIST_FILTER,
    ("GET", "/api/editor-sources/provider_reminder_editor", "subject_id"):
        "The provider reminder router uses AuditedRoute for its awaited permission.denied rows (P01-E, "
        "routes/provider_care_reminders.py). Its editor source is in neither access-row set and writes no access row.",
}


def test_ae5_the_query_table_is_closed_and_labels_only_the_four_editor_sources_and_the_revenue_report():
    from core import audit_route
    assert audit_route._QUERY_RESOURCES == {("GET", t): (key, kind) for t, (key, kind, _) in QUERY_RESOURCE.items()}
    assert len(audit_route._QUERY_RESOURCES) == 5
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


def test_ae5b_every_record_id_query_value_of_a_route_that_can_write_an_access_row_is_labelled_or_kept_as_a_key(client):
    """A route that can write an access row (served by the audited route class, or named by either
    access-row set) and takes a query value named like a record id either names its row's record by
    it (_QUERY_RESOURCES) or is in QUERY_KEYS_ONLY with its reason. A later route with such a value
    fails here until one of the two is stated. Values are found by the name the URL carries (a
    parameter's alias), including those a sub-dependency declares; a handler that reads
    `request.query_params` itself declares nothing and is not seen. Routes not served by the
    audited route class (the customer-tier editor sources among them) write no access row."""
    from fastapi.dependencies.utils import get_flat_dependant
    from core.audit_route import AuditedRoute, _QUERY_RESOURCES
    seen, others = set(), 0
    for route in client.app.routes:
        dependant = getattr(route, "dependant", None)
        if dependant is None:
            continue
        names = {p.alias for p in get_flat_dependant(dependant).query_params} & RECORD_ID_QUERY_NAMES
        if not names:
            continue
        for method in (route.methods or set()) - {"HEAD", "OPTIONS"}:
            key = (method, route.path)
            if isinstance(route, AuditedRoute) or key in ap.GENERIC_ACCESS_ROWS or key in ap.ROUTINE_ACCESS_ROWS:
                seen |= {(method, route.path, name) for name in names}
            else:
                others += 1
    labelled = {(method, template, key) for (method, template), (key, _) in _QUERY_RESOURCES.items()}
    assert not labelled & set(QUERY_KEYS_ONLY)
    assert seen == labelled | set(QUERY_KEYS_ONLY), sorted(seen ^ (labelled | set(QUERY_KEYS_ONLY)))
    for (method, template, name), reason in QUERY_KEYS_ONLY.items():
        assert reason.strip(), (method, template, name)
        if name == "subject_id":
            assert (method, template) not in ap.GENERIC_ACCESS_ROWS | ap.ROUTINE_ACCESS_ROWS, template
    assert others > 0   # routes outside the audited class were seen, and none can write an access row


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


def _g1c_app():
    """A small app on AuditedRoute at the KYC account's and the revenue report's templates. Neither
    is the production route: each returns what it was served, for any kind."""
    from fastapi import APIRouter, FastAPI
    from fastapi.testclient import TestClient
    from core.audit_route import AuditedRoute

    router = APIRouter(route_class=AuditedRoute)

    @router.get("/admin/billing/kyc/accounts/{kind}/{account_id}")
    async def account(kind: str, account_id: str):
        return {"kind": kind, "account": account_id}

    @router.get("/admin/billing/barn-platform-fee/revenue")
    async def revenue(barn_id: Optional[str] = None, note: Optional[str] = None):
        return {"barn": barn_id}

    app = FastAPI()
    app.include_router(router, prefix="/api")
    return TestClient(app)


def test_ae5e_the_kyc_account_and_the_revenue_report_take_their_labels_through_the_route_class(monkeypatch):
    rows = fake_audit_store(monkeypatch)
    c = _g1c_app()

    def last(url):
        r = c.get(url)
        assert r.status_code == 200, (url, r.text[:160])
        return rows.rows[-1]

    kyc = "/api/admin/billing/kyc/accounts/"
    row = last(kyc + "individual/" + "u" * 65)
    assert (row["resource_type"], row["resource_id"]) == ("user", "u" * 64)
    assert row["metadata"]["params"] == {"kind": "individual", "account_id": "u" * 64}
    row = last(kyc + "practice/p-1")
    assert (row["resource_type"], row["resource_id"]) == ("practice", "p-1")
    row = last(kyc + "other/x-1")   # a kind the table does not name labels nothing
    assert (row.get("resource_type"), row.get("resource_id")) == (None, None)
    assert row["metadata"]["params"] == {"kind": "other", "account_id": "x-1"}

    revenue = "/api/admin/billing/barn-platform-fee/revenue"
    row = last(revenue + "?barn_id=b-1&note=QUERY-CANARY")
    assert (row["resource_type"], row["resource_id"]) == ("barn", "b-1")
    assert row["metadata"]["query_keys"] == ["barn_id", "note"] and row["metadata"]["params"] == {}
    assert "QUERY-CANARY" not in str(row)
    assert last(revenue + "?barn_id=" + "b" * 65)["resource_id"] == "b" * 64
    for url in (revenue, revenue + "?note=x", revenue + "?barn_id="):
        row = last(url)
        assert (row.get("resource_type"), row.get("resource_id")) == (None, None), url


def _g1d_app():
    """A small app on AuditedRoute at one admin receipt's template; it returns what it was served."""
    from fastapi import APIRouter, FastAPI
    from fastapi.testclient import TestClient
    from core.audit_route import AuditedRoute

    router = APIRouter(route_class=AuditedRoute)

    @router.get("/editor-commands/admin_user_action_editor/suspend/{request_id}")
    async def receipt(request_id: str, note: Optional[str] = None):
        return {"request_id": request_id}

    app = FastAPI()
    app.include_router(router, prefix="/api")
    return TestClient(app)


def test_ae5f_a_receipt_row_keeps_the_request_id_cut_to_64_and_no_query_value(monkeypatch):
    rows = fake_audit_store(monkeypatch)
    c = _g1d_app()
    url = "/api/editor-commands/admin_user_action_editor/suspend/"
    r = c.get(url + "r" * 65 + "?note=QUERY-CANARY")
    assert r.status_code == 200, r.text[:160]
    row = rows.rows[-1]
    assert (row["resource_type"], row["resource_id"]) == ("editor_command_request", "r" * 64)
    assert row["metadata"]["params"] == {"request_id": "r" * 64}
    assert row["metadata"]["query_keys"] == ["note"] and "QUERY-CANARY" not in str(row)
    assert row["metadata"]["required"] is True
