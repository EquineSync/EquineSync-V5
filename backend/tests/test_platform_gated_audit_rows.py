"""Audit rows written by a request that passed a platform gate.

core/permissions.require_platform_role, and each platform gate written by hand, marks the request once its platform
role check passes, before its privileged-session step (core.logging_config.mark_platform_gated). The mark holds the
request's own audit correlation id, which RequestContextMiddleware makes fresh for every request: a later request never
carries it, and work the request starts (a task made with create_task, a background task) keeps it.
core.audit.build_entry files a marked request's row that names no barn with the platform
(core.audit.PLATFORM_AUDIT_BARN_ID). A row that names its barn keeps it. A refusal at the session step, after the role
check passed, is filed with the platform; a role refusal, or a request that reached no gate, files in the barn of the
account that acted, as before. Rows of the actions that only platform-gated requests write
(core/audit_barn_view.PLATFORM_ONLY_ACTIONS), filed before this in the barn of the account that acted, are left out of
a barn reader's ``GET /api/audit-logs``; the barn's own rows of any other name are still served.

Real app and Mongo, except the test of started work: no platform route starts audited work today, so that test runs the
real middleware, gate and entry builder in a small app of its own. The last test reads the source: every function that
checks a platform role and a privileged session calls the mark, so a gate written later cannot leave it out.
"""
from __future__ import annotations

import ast
import asyncio
import contextvars
import pathlib
import time
import uuid
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from fastapi import BackgroundTasks, FastAPI
from fastapi.testclient import TestClient

from core import audit
from core.auth import create_token
from core.logging_config import audit_correlation_var
from core.middleware import RequestContextMiddleware
from core.permissions import require_platform_role
from privileged_session_support import establish_privileged_session, proven

BARN, OTHER = "pgate-barn", "pgate-other"
STAFF, NOBARN, MANAGER, VET, CUSTOMER, PENDING, PROOF = (
    "pgate-staff", "pgate-nobarn", "pgate-manager", "pgate-vet", "pgate-customer", "pgate-pending", "pgate-proof")
PLATFORM = audit.PLATFORM_AUDIT_BARN_ID

CLAIM = {"kind": "veterinary_license", "credential_label": "Veterinary licence", "issuer": "Synthetic State Board",
         "jurisdiction": "us-ky", "license_number": "SYN-0001", "claimed_expires_at": "2030-12-31"}
# A verify decision records the expiry the authority shows (routes/provider_credentials.py): a year from now.
VERIFY = {"source": "https://board.example.invalid/lookup (synthetic)", "identity_match": True,
          "authority_status_seen": "Active", "evidence_note": "Synthetic rehearsal record",
          "expires_at": (datetime.now(timezone.utc) + timedelta(days=365)).isoformat()}


def _person(uid, role, barn, **extra):
    row = {"id": uid, "email": f"{uid}@example.invalid", "full_name": uid.title(), "role": role,
           "email_verified": True, "account_status": "active", "role_status": "active", **extra}
    if barn is not None:
        row["barn_id"] = barn
    return row


def _seed(db):
    db.barns.insert_many([{"id": BARN, "name": "Gate barn", "status": "active"},
                          {"id": OTHER, "name": "Other barn", "status": "active"}])
    db.users.insert_many([
        _person(STAFF, "admin", BARN, platform_role="super_admin"),
        _person(NOBARN, "admin", None, platform_role="super_admin"),
        _person(MANAGER, "barn_manager", BARN),
        _person(VET, "veterinarian", BARN),
        _person(CUSTOMER, "horse_owner", OTHER),
        _person(PENDING, "trainer", OTHER, role_status="pending_review"),
        # A barn role that is not admin or manager, with a platform role: the push proof lets it through on the latter.
        _person(PROOF, "horse_owner", BARN, platform_role="super_admin"),
    ])
    db.account_memberships.insert_one({"id": f"member-{VET}", "user_id": VET, "account_id": BARN, "barn_id": BARN,
                                       "account_type": "facility", "role": "veterinarian", "role_status": "active",
                                       "membership_status": "active"})


def _staff(db, uid=STAFF):
    return {"Authorization": "Bearer " + establish_privileged_session(db, uid, role="admin")}


def _member(uid, role):
    return {"Authorization": "Bearer " + create_token(uid, role, BARN), "X-Active-Barn": BARN}


def _barns(db, **query):
    return [row.get("barn_id") for row in db.audit_log.find(query).sort("ts", 1)]


def _eventually(db, **query):
    """A denial is written by a task the gate schedules, so it can land just after the response."""
    deadline = time.monotonic() + 5
    while not db.audit_log.count_documents(query) and time.monotonic() < deadline:
        time.sleep(0.05)
    return _barns(db, **query)


def _denials(db, uid):
    """The barns of every permission.denied row the account caused. The gate's own row is written by a task the gate
    schedules, so it is waited for; a route that records its 403s (core.audit_route.AuditedRoute) adds a row of its own
    for a refusal that is not about the platform role."""
    _eventually(db, action="permission.denied", actor_user_id=uid, resource_id={"$not": {"$regex": "^route:"}})
    return set(_barns(db, action="permission.denied", actor_user_id=uid))


def _served(client, headers, **params):
    got = client.get("/api/audit-logs", headers=headers, params={"limit": 200, **params})
    assert got.status_code == 200, got.text
    return got.json()


def test_a_platform_read_is_filed_with_the_platform_and_the_barn_requests_after_it_stay_in_the_barn(
        client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    assert client.get("/api/admin/portal/me", headers=_staff(db)).status_code == 200

    assert _barns(db, action="admin.portal.me", actor_user_id=STAFF) == [PLATFORM]
    manager = _member(MANAGER, "barn_manager")
    assert "admin.portal.me" not in {row["action"] for row in _served(client, manager)["items"]}
    # The barn's own requests on the same client, after the platform one, file in the barn as before: the manager's
    # read of the log, and the denial of the manager's try at the platform route (a role refusal sets no mark).
    assert _barns(db, action="audit_logs.view", actor_user_id=MANAGER) == [BARN]
    assert client.get("/api/admin/portal/me", headers=manager).status_code == 403
    assert _denials(db, MANAGER) == {BARN}
    # Staff who hold the role but are on no proven session pass the role check and are refused at the session step:
    # that refusal is platform activity.
    unproven = {"Authorization": "Bearer " + create_token(STAFF, "admin", BARN)}
    assert client.get("/api/admin/portal/me", headers=unproven).status_code == 403
    assert _denials(db, STAFF) == {PLATFORM}


def test_a_platform_read_by_staff_with_no_barn_is_filed_with_the_platform_not_the_primary_barn(
        client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    assert client.get("/api/admin/portal/me", headers=_staff(db, NOBARN)).status_code == 200

    assert _barns(db, action="admin.portal.me", actor_user_id=NOBARN) == [PLATFORM]


@pytest.fixture
def credentials(monkeypatch):
    monkeypatch.setenv("PROVIDER_FEATURES", "credentials")


def test_a_platform_decision_is_filed_with_the_platform_and_the_providers_own_claims_stay_in_the_barn(
        client, isolated_app_database, credentials):
    db = isolated_app_database
    _seed(db)
    vet = _member(VET, "veterinarian")
    made = client.post("/api/service-provider/credentials", headers=vet, json=CLAIM)
    assert made.status_code == 200, made.text
    decided = client.post(f"/api/admin/provider-credentials/{made.json()['id']}/decision", headers=_staff(db),
                          json={"action": "verify", "expected_revision": 0, **VERIFY})
    assert decided.status_code == 200, decided.text
    again = client.post("/api/service-provider/credentials", headers=vet,
                        json={**CLAIM, "license_number": "SYN-0002"})
    assert again.status_code == 200, again.text

    assert _barns(db, action="provider_credential.verify") == [PLATFORM]
    # The same file's provider routes pass no platform gate: both claims, one before the decision and one after it,
    # stay in the provider's barn.
    assert _barns(db, action="provider_credential.claimed") == [BARN, BARN]


def test_an_admin_action_claim_is_filed_with_the_platform_and_a_row_that_names_its_barn_keeps_it(
        client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    staff = _staff(db)
    suspended = client.post(f"/api/admin/portal/users/{CUSTOMER}/suspend",
                            headers={**staff, "Idempotency-Key": "suspend-" + uuid.uuid4().hex[:12]})
    assert suspended.status_code == 200, suspended.text
    approved = client.post(f"/api/admin/review-queue/{PENDING}/approve", headers=staff)
    assert approved.status_code == 200, approved.text

    claimed = _barns(db, resource_id=CUSTOMER, action={"$regex": r"^admin\.user\.suspend"})
    assert claimed and set(claimed) == {PLATFORM}
    # The review decision names the barn of the account it decides, and keeps it.
    assert _barns(db, action="admin.review_queue.approved") == [OTHER]


def test_a_refusal_after_the_platform_gate_passed_is_filed_with_the_platform(client, isolated_app_database):
    """Once the gate has passed, a refusal later in the same request is platform activity too: here the step-up that
    the retention pass's apply run asks for after its gate, from staff whose step-up has lapsed. A role refusal marks
    nothing (above)."""
    db = isolated_app_database
    _seed(db)
    stale = {"Authorization": "Bearer " + establish_privileged_session(db, STAFF, role="admin", step_up=False)}
    assert client.post("/api/admin/retention/run", json={"apply": True}, headers=stale).status_code == 403

    assert _eventually(db, action="permission.denied", actor_user_id=STAFF, resource_id="admin:step_up") == [PLATFORM]

def test_work_a_platform_request_starts_is_filed_with_the_platform_and_the_next_request_is_not():
    staff = proven({"id": STAFF, "role": "admin", "barn_id": BARN, "platform_role": "super_admin"})
    filed = []

    async def entry(label):
        filed.append((label, audit.build_entry(action="pgate.work", user=staff)["barn_id"]))

    app = FastAPI()

    @app.get("/gated")
    async def gated(background: BackgroundTasks):
        require_platform_role(staff, "super_admin")
        await asyncio.create_task(entry("task"))
        background.add_task(entry, "background")
        return {}

    @app.get("/open")
    async def open_route(background: BackgroundTasks):
        await asyncio.create_task(entry("task"))
        background.add_task(entry, "background")
        return {}

    local = TestClient(RequestContextMiddleware(app))
    assert local.get("/gated").status_code == 200
    assert local.get("/open").status_code == 200

    assert filed == [("task", PLATFORM), ("background", PLATFORM), ("task", BARN), ("background", BARN)]

    def one_context():
        # A gate passed with no request id marks nothing, and a mark made under one request id is not read under the
        # next one: what a context carried from one request to another would hold.
        require_platform_role(staff, "super_admin")
        seen = [audit.build_entry(action="pgate.work", user=staff)["barn_id"]]
        audit_correlation_var.set("pgate-request-1")
        require_platform_role(staff, "super_admin")
        seen.append(audit.build_entry(action="pgate.work", user=staff)["barn_id"])
        audit_correlation_var.set("pgate-request-2")
        seen.append(audit.build_entry(action="pgate.work", user=staff)["barn_id"])
        return seen

    assert contextvars.copy_context().run(one_context) == [BARN, PLATFORM, BARN]


def test_old_rows_of_platform_only_actions_are_not_served_to_a_barn_reader_and_the_barns_own_rows_are(
        client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    # Rows platform requests filed before in the barn of the account that acted, with the intent rows required_action
    # writes beside them, then the barn's own rows. Names are matched whole: a name that shares a family with a listed
    # one, or that a barn route also writes, is still served.
    old = ["admin.portal.me", "admin.portal.read.horses", "identity_duplicate.viewed", "admin.user.suspend",
           "admin.user.suspend.intent", "provider_credential.verify", "admin.billing.dunning.tick.intent",
           "admin.billing.dunning.tick", "admin.care_reminders.run", "admin.assist.read.account",
           "admin.assist.read.facility", "admin.assist.read.search", "admin.assist.read.horse",
           "admin.assist.read.features",
           # Names a gate hands to a shared writer (the action-claims runner, a helper with one gated caller) or builds.
           *("admin.billing." + name for name in (
               "payouts_backfilled", "resync", "webhook_event_note", "fee_tier.assign", "kyc.review",
               "kyc.override.hold", "kyc.override.lift", "kyc.resync", "barn_platform_fee.assign",
               "refund.reconcile", "void.reconcile", "credit.reconcile", "provider_invoice.void.reconcile",
               "provider_invoice.refund.reconcile", "invoice.checkout_lookup", "invoice.checkout_lookup.receipt_marked",
               "provider_invoice.checkout_lookup", "invoice.checkout_settle", "provider_invoice.checkout_settle",
               "invoice.checkout_release", "provider_invoice.checkout_release", "free_period.reopen",
               "free_period.extend", "free_period.shorten")),
           "admin.facility.updated", "admin.facility.disabled", "admin.facility.reenabled",
           "admin.portal.support.status_change", "admin.portal.support.assign", "admin.portal.support.add_note",
           "admin.retention.recovery.rewrap", "admin.retention.run", "admin.retention.legal_hold.place",
           "admin.retention.legal_hold.lift", "retention.legal_hold.placed", "retention.legal_hold.lifted",
           "admin.subscriptions.email_pass", "account.birthdate_corrected", "rider.age_corrected_by_support",
           "rider.age_corrected_by_support.notice"]
    own = ["horse.created", "provider_credential.claimed", "testimonial_consent.revoked",
           "notifications.push.proof_send", "admin.review_queue.approved", "retention.run_completed",
           "rider.age_corrected"]
    db.audit_log.insert_many([
        {"id": f"pgate-row-{n}", "action": name, "barn_id": BARN, "actor_user_id": STAFF if name in old else MANAGER,
         "resource_type": "pgate_row", "resource_id": f"pgate-res-{n}", "outcome": "success",
         "ts": f"2026-12-01T00:{n // 60:02d}:{n % 60:02d}+00:00"}
        for n, name in enumerate(old + own)])

    served = _served(client, _member(MANAGER, "barn_manager"), resource_type="pgate_row")
    assert sorted(row["action"] for row in served["items"]) == sorted(own) and served["total"] == len(own)
    assert _served(client, _member(MANAGER, "barn_manager"), action="admin.portal.me")["total"] == 0
    # A platform reader is still served every row.
    everyone = _served(client, _staff(db), resource_type="pgate_row")
    assert sorted(row["action"] for row in everyone["items"]) == sorted(old + own)


# The platform gates written by hand: each calls the same mark at the same point, after its role check and before its
# session step. Each case below reaches its route's own unnamed audit row with the least it needs: the
# batch passes and Stripe are stand-ins, and the comp's end finds the plan changed, so it writes nothing to the plan.

async def _ran(*_args, **_kwargs):
    return {"stats": {"ran": 1}}


async def _found_it_changed(*_args, **_kwargs):
    return None


def _open_checkout(*_args, **_kwargs):
    """Stripe as the resync reads it: an open Checkout with nothing paid, which the resync records as unchanged."""
    sessions = SimpleNamespace(retrieve=lambda sid: {"id": sid, "status": "open", "payment_status": "unpaid"})
    return SimpleNamespace(v1=SimpleNamespace(checkout=SimpleNamespace(sessions=sessions)))


def _dunning(db, monkeypatch):
    from routes import admin_billing_actions
    monkeypatch.setattr(admin_billing_actions, "run_dunning_tick", _ran)


def _comp(db, monkeypatch):
    from core import comped_plans
    db.subscriptions.insert_one({"id": "pgate-comp", "billing_provider": comped_plans.PROVIDER, "status": "active",
                                 "barn_id": OTHER, "plan_tier_code": "synthetic"})
    monkeypatch.setattr(comped_plans, "apply_end", _found_it_changed)


def _dispute(db, monkeypatch):
    monkeypatch.setenv("FINANCE_FEATURES", "invoice_disputes")
    db.dispute_cases.insert_one({"id": "pgate-case", "source": "barn_invoice", "kind": "unauthorized_payment_report",
                                 "barn_invoice_id": "pgate-invoice", "barn_id": OTHER, "status": "open", "version": 0})


def _resync(db, monkeypatch):
    from routes import trainer_billing_packages
    db.trainer_package_purchases.insert_one({"id": "pgate-purchase", "status": "pending",
                                             "stripe_checkout_session_id": "cs_pgate"})
    monkeypatch.setattr(trainer_billing_packages, "stripe_client", _open_checkout)


def _no_setup(db, monkeypatch):
    return None


def _care(db, monkeypatch):
    from core import provider_care_reminders
    monkeypatch.setattr(provider_care_reminders, "run_reminder_pass", _ran)


@pytest.mark.parametrize("route, body, status, action, setup", [
    pytest.param("POST /api/admin/billing/dunning/tick", None, 200, "admin.billing.dunning.tick", _dunning,
                 id="billing-authority"),
    pytest.param("POST /api/admin/billing/comps/pgate-comp/end", {"reason": "Synthetic end for the gate test"}, 409,
                 "admin.billing.comp.end", _comp, id="comp-authority"),
    pytest.param("GET /api/platform/invoice-dispute-reviews/pgate-case", None, 200, "invoice.dispute_review_read",
                 _dispute, id="dispute-closer"),
    pytest.param("POST /api/admin/billing/trainer-package-purchases/pgate-purchase/resync", None, 200,
                 "admin.billing.trainer_package_purchase.resync", _resync, id="trainer-package-resync"),
    pytest.param("POST /api/admin/provider-invoices/run", None, 200, "admin.provider_invoices.automation_run",
                 _no_setup, id="provider-invoice-run"),
    pytest.param("POST /api/admin/care-reminders/run", None, 200, "admin.care_reminders.run", _care,
                 id="care-reminder-run"),
])
def test_a_hand_written_platform_gate_that_passes_files_its_requests_unnamed_rows_with_the_platform(
        client, isolated_app_database, monkeypatch, route, body, status, action, setup):
    db = isolated_app_database
    _seed(db)
    setup(db, monkeypatch)
    method, path = route.split(" ", 1)
    got = client.request(method, path, json=body, headers={**_staff(db), "Idempotency-Key": uuid.uuid4().hex})
    assert got.status_code == status, got.text

    assert set(_barns(db, action=action, actor_user_id=STAFF)) == {PLATFORM}


def test_at_a_hand_written_gate_a_role_holders_refusal_goes_to_the_platform_and_a_role_refusal_stays_in_the_barn(
        client, isolated_app_database, monkeypatch):
    """The billing gate marks the request once its role check passes, before the session step. A barn manager, with no
    platform role, is refused at the role check and stays in the barn. Staff whose step-up has lapsed pass the role
    check and are refused at the session step: platform activity. The same staff refused on an MFA route, which checks
    a session but is no platform gate, stay in the barn. With a fresh step-up they pass."""
    db = isolated_app_database
    _seed(db)
    _dunning(db, monkeypatch)
    assert client.post("/api/admin/billing/dunning/tick", headers=_member(MANAGER, "barn_manager")).status_code == 403
    assert _barns(db, action="permission.denied", actor_user_id=MANAGER) == [BARN]
    stale = {"Authorization": "Bearer " + establish_privileged_session(db, STAFF, role="admin", step_up=False)}
    assert client.post("/api/admin/billing/dunning/tick", headers=stale).status_code == 403
    assert _eventually(db, action="permission.denied", actor_user_id=STAFF, resource_id="admin:step_up") == [PLATFORM]
    unproven = {"Authorization": "Bearer " + create_token(STAFF, "admin", BARN)}
    assert client.post("/api/auth/mfa/step-up", headers=unproven, json={"code": "000000"}).status_code == 403
    assert _eventually(db, action="permission.denied", actor_user_id=STAFF,
                       resource_id="admin:privileged_session") == [BARN]
    assert client.post("/api/admin/billing/dunning/tick", headers=_staff(db)).status_code == 200

    assert set(_barns(db, action="admin.billing.dunning.tick", actor_user_id=STAFF)) == {PLATFORM}


def test_a_lapsed_step_up_on_the_platform_dispute_close_is_filed_with_the_platform(client, isolated_app_database,
                                                                                   monkeypatch):
    """The platform dispute close checks the platform billing role itself and asks for a step-up before its closer
    gate: staff whose step-up has lapsed pass the role check and are refused at the step-up, which is platform
    activity."""
    db = isolated_app_database
    _seed(db)
    _dispute(db, monkeypatch)
    stale = {"Authorization": "Bearer " + establish_privileged_session(db, STAFF, role="admin", step_up=False)}
    closed = client.post("/api/platform/invoice-dispute-reviews/pgate-case/close", headers=stale,
                         json={"outcome": "no_change", "note": "synthetic close"})
    assert closed.status_code == 403

    assert _eventually(db, action="permission.denied", actor_user_id=STAFF, resource_id="admin:step_up") == [PLATFORM]


def test_a_push_proof_is_filed_with_the_platform_only_when_the_platform_role_let_it_through(
        client, isolated_app_database, monkeypatch, tmp_path):
    """A barn admin or manager may send the proof to their own device on that barn role; anyone else needs a platform
    role and a privileged session, and only that branch is a platform gate."""
    from core import fcm_push
    key = tmp_path / "sa.json"
    key.write_text("{}", encoding="utf-8")
    monkeypatch.setenv("FCM_PROJECT_ID", "pgate-project")
    monkeypatch.setenv("FCM_SERVICE_ACCOUNT_FILE", str(key))

    async def delivered(*_args, **_kwargs):
        return {"provider": fcm_push.PROVIDER, "http_status": 200, "provider_ok": True, "message_id_present": True}
    monkeypatch.setattr(fcm_push, "send_message", delivered)
    db = isolated_app_database
    _seed(db)
    for uid, role, letter in ((PROOF, "horse_owner", "p"), (STAFF, "admin", "s")):
        headers = {"Authorization": "Bearer " + establish_privileged_session(db, uid, role=role)}
        token = "cGdhdGUtcHJvb2Y:APA91bF" + letter * 120
        assert client.post("/api/notifications/push-token", headers=headers,
                           json={"provider": "fcm", "push_token": token, "platform": "ios"}).status_code == 200
        sent = client.post("/api/notifications/push-proof/send-me", headers=headers)
        assert sent.status_code == 200, sent.text

    assert _barns(db, action="notifications.push.proof_send", actor_user_id=PROOF) == [PLATFORM]
    # Staff who are also the barn's admin send it on the barn role: no platform gate ran, so it stays in the barn, and
    # the barn's manager is served it (the action is written by barn admins too, so it is not hidden).
    assert _barns(db, action="notifications.push.proof_send", actor_user_id=STAFF) == [BARN]
    served = _served(client, _member(MANAGER, "barn_manager"), action="notifications.push.proof_send")
    assert [row["actor_user_id"] for row in served["items"]] == [STAFF]


def _own_calls(function):
    """The names a function calls in its own body, leaving out the functions defined inside it, each with the line of
    its first call."""
    lines, todo = {}, list(function.body)
    while todo:
        node = todo.pop()
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda, ast.ClassDef)):
            continue
        if isinstance(node, ast.Call):
            name = node.func.attr if isinstance(node.func, ast.Attribute) else getattr(node.func, "id", None)
            lines[name] = min(lines.get(name, node.lineno), node.lineno)
        todo.extend(ast.iter_child_nodes(node))
    return lines


def test_every_function_that_checks_a_platform_role_and_a_privileged_session_marks_the_request_between_them():
    """A platform gate is a function that checks a platform role (has_platform_role) and a privileged session
    (privileged_session.enforce or enforce_step_up). Each calls the mark after its role check and before its session
    step, so a refusal at the session step is filed with the platform and a role refusal is not."""
    backend = pathlib.Path(__file__).resolve().parents[1]
    gates = []
    for path in sorted(backend.rglob("*.py")):
        if {"tests", ".venv", "site-packages", "node_modules"} & set(path.relative_to(backend).parts):
            continue
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                calls = _own_calls(node)
                if "has_platform_role" in calls and calls.keys() & {"enforce", "enforce_step_up"}:
                    gates.append((f"{path.relative_to(backend)}:{node.lineno} {node.name}", node.name, calls))

    assert {name for _, name, _ in gates} >= {
        "require_platform_role", "_require_platform_billing_authority", "_require_comp_authority",
        "require_platform_closer", "platform_close_dispute", "resync_purchase_from_stripe", "run_automation_now",
        "run_now", "send_push_proof_to_self"}
    def placed(calls):
        session = min(calls[name] for name in ("enforce", "enforce_step_up") if name in calls)
        return calls["has_platform_role"] < calls.get("mark_platform_gated", 0) < session

    assert [where for where, _, calls in gates if not placed(calls)] == []
