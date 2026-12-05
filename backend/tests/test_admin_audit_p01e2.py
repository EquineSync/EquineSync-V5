"""P01-E2 (ADM-005 part 2, D-08a): the 77 Founder-approved audit classes.

AE-1 holds core/audit_policy.py to the approved table (decisions/
founder_decisions_2026-10-18/audit_route_classifications_approved.csv) and to
the APG-01 permission matrix's F-PM-4 list. AE-2 … AE-4 exercise the fail-closed
reads through the real application on the local database: an access row is
acknowledged before anything is disclosed, a store that does not acknowledge
turns the read into a 503, the routine reads still answer and count the loss.
"""
from __future__ import annotations

import csv
import io
import os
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
from idempotency_test_support import auto_keyed  # noqa: E402
from core import audit_policy as ap  # noqa: E402
from core.audit_route import ACCESS_ACTION  # noqa: E402
from privileged_session_support import establish_privileged_session  # noqa: E402

TABLE = ROOT / "docs" / "admin_portal" / "decisions" / "founder_decisions_2026-10-18" / "audit_route_classifications_approved.csv"
MATRIX = ROOT / "docs" / "admin_portal" / "APG-01_PERMISSION_MATRIX_D02_D05.csv"


def _table():
    with TABLE.open(encoding="utf-8-sig", newline="") as fh:
        return {(r["method"], r["path"]): r for r in csv.DictReader(fh)}


# ---------------------------------------------------------------------------
# AE-1: the policy module is the approved table, route by route.

POST_D08A_UNRESOLVED = frozenset({
    ("POST", "/api/admin/billing/kyc/accounts/{kind}/{account_id}/resync"),
    ("POST", "/api/admin/billing/barn-credit/applications/{entry_id}/give-back"),
    ("POST", "/api/admin/billing/invoices/{invoice_id}/checkout-lookup"),
    ("POST", "/api/admin/billing/provider-invoices/{invoice_id}/checkout-lookup"),
    ("POST", "/api/admin/billing/invoices/{invoice_id}/checkout-settle"),
    ("POST", "/api/admin/billing/provider-invoices/{invoice_id}/checkout-settle"),
})

def test_ae1_the_77_approved_classes_are_implemented_exactly_and_nothing_stays_unresolved():
    table = _table()
    assert len(table) == 77
    reads = {k for k, r in table.items() if r["approved_audit_class"] == "FAIL_CLOSED_READ"}
    actions = {k for k, r in table.items() if r["approved_audit_class"] == "FAIL_CLOSED_ACTION"}
    routine = {k for k, r in table.items() if r["approved_audit_class"] == "ROUTINE_READ"}
    assert (len(reads), len(actions), len(routine)) == (45, 29, 3)
    assert ap._D08A_FAIL_CLOSED_READS == reads == ap.GENERIC_ACCESS_ROWS
    assert ap._D08A_FAIL_CLOSED_ACTIONS == actions
    assert ap._D08A_ROUTINE_READS == routine
    for k in actions:
        assert ap.ACTION_CLASS[k] == table[k]["action_subtype"], k
        assert ap.classify(*k) == f"fail_closed_action:{table[k]['action_subtype']}"
    for k in reads:
        assert ap.classify(*k) == "fail_closed_read", k
    for k in routine:
        assert ap.classify(*k) == "routine_read", k
    # P01-E's own classes are untouched and the sets stay disjoint.
    assert ap._ASSIST_READS <= ap.FAIL_CLOSED_READS and len(ap._ASSIST_READS) == 4
    # P01-E's 18 actions plus the two comped-plan actions main added (#725)
    assert ap._P01E_FAIL_CLOSED_ACTIONS <= ap.FAIL_CLOSED_ACTIONS and len(ap._P01E_FAIL_CLOSED_ACTIONS) == 18 + 2
    assert ap._P01E_ROUTINE_READS <= ap.ROUTINE_READS and len(ap._P01E_ROUTINE_READS) == 13
    assert not (ap.FAIL_CLOSED_READS & ap.FAIL_CLOSED_ACTIONS) and not (ap.FAIL_CLOSED_READS & ap.ROUTINE_READS)
    # the routes main added after D-08a await a Founder class (FF-33-R004, FU-FIN-05, FF-33-R001)
    assert ap.UNRESOLVED == POST_D08A_UNRESOLVED and len(ap.ALL_CLASSIFIED) == 4 + (18 + 2) + 13 + 77 + 6
    # the five D-08b packets plus the routes named on main as outside these routers
    # (#551's three provider-credential routes, then 26 more from later main features, then the
    # digest and weekly-recap run-now routes and the birthdate corrections route, then #1706's reopen)
    assert len(ap.OUTSIDE_P01E_ROUTERS) == 5 + 3 + 26 + 3 + 1 and not (ap.OUTSIDE_P01E_ROUTERS & ap.ALL_CLASSIFIED)
    # F-PM-4: the uncovered platform routes are exactly the matrix's list, and not classified.
    with MATRIX.open(encoding="utf-8", newline="") as fh:
        uncovered = {(r["method"], r["path"]) for r in csv.DictReader(fh) if "F-PM-4" in r["d08_audit_class"]}
    assert ap.UNCOVERED_PLATFORM_ROUTES == uncovered and len(uncovered) == 16
    assert not (ap.UNCOVERED_PLATFORM_ROUTES & ap.ALL_CLASSIFIED)
    for k in uncovered:
        assert ap.classify(*k) == "uncovered"


# ---------------------------------------------------------------------------
# AE-2 … AE-4: the fail-closed reads through the real application.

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
    import re
    out = re.sub(r"\{[^}]+\}", "p01e2-none", out)
    if out.endswith("/reports/export.csv"):
        out += "?type=facilities"  # the export requires its report type
    return out


@pytest.fixture
def actor(client, isolated_app_database):
    uid, barn, headers = _super_admin(isolated_app_database)
    # P01-E2 (R-487-D08): every mutating call names one operation; `raw` sends exactly what a test gives it
    return SimpleNamespace(db=isolated_app_database, client=auto_keyed(client), raw=client, uid=uid, barn=barn,
                           headers=headers)


def _access_rows(db, template: str):
    return list(db.audit_log.find({"action": ACCESS_ACTION, "metadata.route": f"GET {template}"}))


def test_ae2_every_fail_closed_read_writes_an_acknowledged_access_row_before_it_answers(actor):
    """Normal path on the local store: a 2xx answer always has exactly one
    `admin.read.access` row naming the route, the path ids and the query keys
    (no values, no record content); a refusal (404 / 403 / 422 on a placeholder
    id) writes none, because nothing was disclosed."""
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
            assert row["metadata"]["required"] is True and "params" in row["metadata"]
            for v in row["metadata"]["params"].values():
                assert len(v) <= 64
            assert "query_values" not in row["metadata"]
        else:
            assert len(rows) == before, (template, r.status_code, r.text[:120])
        assert r.status_code != 500, (template, r.text[:200])
    # The list routes with no path id must answer on a plain store; the detail routes
    # with the actor's own ids too.
    expect_200 = {"/api/admin/portal/users", "/api/admin/portal/facilities", "/api/admin/portal/support",
                  "/api/admin/portal/subscriptions", "/api/admin/portal/payments", "/api/admin/portal/dunning",
                  "/api/admin/portal/billing-events", "/api/admin/portal/audit-logs", "/api/admin/portal/activity",
                  "/api/admin/portal/alerts", "/api/admin/portal/horses", "/api/admin/portal/approvals",
                  "/api/admin/portal/users/{user_id}", "/api/admin/portal/facilities/{barn_id}",
                  "/api/admin/billing/kyc/accounts", "/api/admin/billing/provider-invoices",
                  "/api/admin/billing/barn-platform-fee/revenue", "/api/admin/retention/runs",
                  "/api/admin/retention/legal-holds", "/api/admin/retention/recovery/inventory"}
    missing = sorted(expect_200 - set(answered))
    assert not missing, missing
    # The four Assist reads keep their own required row and get no second one.
    for method, template in ap._ASSIST_READS:
        assert not _access_rows(actor.db, template)


def test_ae3_a_store_that_does_not_acknowledge_turns_every_fail_closed_read_into_a_503_with_nothing_disclosed(actor, monkeypatch):
    store = _Refusing()
    monkeypatch.setattr(audit, "db", SimpleNamespace(audit_log=store))
    audit.reset_health_for_tests()
    leaked = []
    for method, template in sorted(ap.GENERIC_ACCESS_ROWS):
        r = actor.client.get(_url(template, actor.uid, actor.barn), headers=actor.headers)
        if r.status_code == 200:
            leaked.append(template)
        if template in ("/api/admin/portal/users", "/api/admin/portal/users/{user_id}", "/api/admin/portal/facilities",
                        "/api/admin/portal/support", "/api/admin/portal/audit-logs", "/api/admin/retention/runs",
                        "/api/admin/billing/kyc/accounts", "/api/admin/portal/reports/export.csv"):
            assert r.status_code == 503, (template, r.status_code, r.text[:160])
            assert r.json()["detail"]["code"] == "audit_unavailable", r.text[:160]
    assert leaked == [], leaked
    assert store.attempts >= 20
    # The refusal is visible on the health indication (process-local, P01-E).
    h = audit.health()
    assert h["failures_in_window"] >= 20 and h["degraded"] is True


def test_ae4_the_three_routine_reads_still_answer_when_the_store_is_down_and_the_loss_is_counted(actor, monkeypatch):
    store = _Refusing()
    monkeypatch.setattr(audit, "db", SimpleNamespace(audit_log=store))
    audit.reset_health_for_tests()
    for method, template in sorted(ap._D08A_ROUTINE_READS):
        r = actor.client.get(_url(template, actor.uid, actor.barn), headers=actor.headers)
        assert r.status_code == 200, (template, r.status_code, r.text[:160])
    assert store.attempts == 3 and audit.health()["failures_in_window"] == 3
    # On a working store the same three reads leave a fail-open access row each.
    monkeypatch.undo()
    for method, template in sorted(ap._D08A_ROUTINE_READS):
        before = len(_access_rows(actor.db, template))
        assert actor.client.get(_url(template, actor.uid, actor.barn), headers=actor.headers).status_code == 200
        rows = _access_rows(actor.db, template)
        assert len(rows) == before + 1 and rows[-1]["metadata"]["required"] is False


# ---------------------------------------------------------------------------
# AE-5 … AE-7: the fail-closed actions through the real application.

from bson import ObjectId  # noqa: E402


def _intent_and_outcome(db, action: str, since: int):
    # R-487-01: a durable action's intent row has a deterministic string _id, so rows are
    # ordered by their write time, not by ObjectId.
    rows = list(db.audit_log.find({"action": {"$in": [action + ".intent", action]}}).sort([("ts", 1), ("_id", 1)]))[since:]
    intents = [r for r in rows if r["action"] == action + ".intent"]
    outcomes = [r for r in rows if r["action"] == action]
    return intents, outcomes


class _Flaky:
    """An audit store that refuses on demand."""
    def __init__(self, real):
        self.real = real
        self.refuse = False
        self.attempts = 0

    async def insert_one(self, doc):
        self.attempts += 1
        if self.refuse:
            raise RuntimeError("audit store unavailable (injected)")
        return await self.real.insert_one(doc)


@pytest.fixture
def actions(actor, monkeypatch):
    """The twenty canonical D-08a actions wired in P01-E2 (N-487-01: 20
    canonical routes + 9 editor aliases = the 29 approved action rows), each
    with its fixture rows, request, the audit action name and a probe that
    reads the state the action changes. Provider calls are stubbed; nothing
    leaves. Nineteen are driven here; the twentieth, the starter reset, is
    refused before any effect since R-487-D06 (AE-5b)."""
    import routes.admin_billing_actions as billing
    import routes.subscriptions_webhook_handlers as handlers
    from core import recovery_disposition
    db, me, barn = actor.db, actor.uid, actor.barn
    calls = {"stripe_list": 0, "record_payouts": 0, "resync": 0, "resync_sub": 0, "rewrap": 0}

    def user(**over):
        uid = uuid.uuid4().hex
        db.users.insert_one({"id": uid, "email": f"t-{uid[:8]}@example.com", "role": "horse_owner", "barn_id": barn,
                             "role_status": "active", "account_status": "active", "full_name": "Target", **over})
        return uid
    pending_a, pending_b, pending_c = user(role_status="pending_review"), user(role_status="pending_review"), user(role_status="pending_review")
    suspended = user(account_status="suspended")
    vet = user(role="veterinarian", stripe_connect_account_id="acct_p01e2", stripe_connect_status="pending")
    vet2 = user(role="veterinarian", stripe_connect_account_id="acct_p01e2b", stripe_connect_status="pending")
    db.barns.update_one({"id": barn}, {"$set": {"status": "disabled", "disabled_reason": "x"}})
    barn2 = uuid.uuid4().hex
    db.barns.insert_one({"id": barn2, "name": "Before", "status": "active"})
    t_oid = ObjectId(); db.support_tickets.insert_one({"_id": t_oid, "id": "tk_" + uuid.uuid4().hex[:8], "status": "new", "internal_notes": []})
    t_ref = f"st_{t_oid}"
    e_oid = ObjectId(); db.billing_events.insert_one({"_id": e_oid, "type": "invoice.paid"})
    e_ref = f"ae_{e_oid}"
    db.subscriptions.insert_one({"id": "sub_row_p01e2", "stripe_subscription_id": "sub_p01e2", "provider": "stripe", "status": "active"})
    # N-487-01: the practice fee tier (shared assignment helper) and the starter reset
    from core.provider_practices import FLAG as PRACTICE_FLAG
    monkeypatch.setenv(PRACTICE_FLAG, "true")
    practice = "prac_" + uuid.uuid4().hex[:10]
    db.provider_practices.insert_one({"id": practice, "name": "P01-E2 Practice", "legal_name": "P01-E2 Practice LLC",
                                      "category": "veterinary"})

    class _Listing(list):
        pass

    class _Stripe:
        class v1:
            class payouts:
                @staticmethod
                def list(params=None, options=None):
                    calls["stripe_list"] += 1
                    return _Listing()
    monkeypatch.setattr(billing, "stripe_client", lambda key: _Stripe())
    monkeypatch.setattr(billing.payouts, "payouts_from_listing", lambda listing: [])

    async def _record(dbx, account_id, items, request=None):
        calls["record_payouts"] += 1
        return []
    monkeypatch.setattr(billing.payouts, "record_listed_payouts", _record)

    async def _resolve(dbx, obj):
        return {"kind": "provider"}, {"id": vet}, None
    monkeypatch.setattr(billing.kyc, "resolve_account_target", _resolve)

    async def _resync(dbx, kind, stripe_id):
        calls["resync"] += 1
        return {"subscription_id": stripe_id, "kind": kind}
    monkeypatch.setattr(handlers, "resync_from_stripe", _resync)

    async def _resync_sub(dbx, sid):
        calls["resync_sub"] += 1
        return {"subscription_id": sid}
    monkeypatch.setattr(handlers, "resync_subscription_from_stripe", _resync_sub)

    async def _rewrap(dbx, *, apply=False, limit=500, after=None):
        calls["rewrap"] += 1 if apply else 0
        return {"applied": 1 if apply else 0, "scanned": 1, "dry_run": not apply}
    monkeypatch.setattr(recovery_disposition, "rewrap_batch", _rewrap)

    def probe_user(uid, field):
        return lambda: db.users.find_one({"id": uid}, {"_id": 0, field: 1}).get(field)
    return calls, [
        ("POST", f"/api/admin/portal/users/{pending_a}/approve", {}, "admin.user.approve", probe_user(pending_a, "role_status")),
        ("POST", f"/api/admin/portal/users/{pending_b}/reject", {"review_note": "p01e2"}, "admin.user.reject", probe_user(pending_b, "role_status")),
        ("POST", f"/api/admin/portal/users/{pending_c}/request-info", {"review_note": "p01e2"}, "admin.user.request_info", probe_user(pending_c, "review_note")),
        ("POST", f"/api/admin/portal/users/{suspended}/reactivate", {}, "admin.user.reactivate", probe_user(suspended, "account_status")),
        ("PATCH", f"/api/admin/portal/facilities/{barn2}", {"name": "After"}, "admin.facility.updated", lambda: db.barns.find_one({"id": barn2})["name"]),
        ("POST", f"/api/admin/portal/facilities/{barn}/reenable", {}, "admin.facility.reenabled", lambda: db.barns.find_one({"id": barn})["status"]),
        ("POST", f"/api/admin/portal/support/{t_ref}/status", {"status": "in_progress"}, "admin.portal.support.status_change", lambda: db.support_tickets.find_one({"_id": t_oid})["status"]),
        ("POST", f"/api/admin/portal/support/{t_ref}/assign", {"assignee_user_id": me}, "admin.portal.support.assign", lambda: db.support_tickets.find_one({"_id": t_oid}).get("assignee_user_id")),
        ("POST", f"/api/admin/portal/support/{t_ref}/notes", {"body": "SECRET-NOTE-BODY-p01e2"}, "admin.portal.support.add_note", lambda: len(db.support_tickets.find_one({"_id": t_oid})["internal_notes"])),
        ("PUT", f"/api/admin/billing/providers/{vet}/fee-tier", {"tier": "standard", "reason": "p01e2"}, "admin.billing.fee_tier.assign", lambda: db.users.find_one({"id": vet}).get("provider_billing_tier")),
        ("PUT", f"/api/admin/billing/barns/{barn}/platform-fee", {"mode": "waived", "reason": "p01e2"}, "admin.billing.barn_platform_fee.assign", lambda: (db.barns.find_one({"id": barn}).get("platform_fee_policy") or {}).get("mode")),
        ("POST", f"/api/admin/billing/kyc/accounts/individual/{vet2}/review", {"outcome": "cleared", "note": "p01e2 review"}, "admin.billing.kyc.review", lambda: db.provider_kyc_reviews.count_documents({"user_id": vet2})),
        ("POST", f"/api/admin/billing/kyc/accounts/individual/{vet}/override", {"action": "hold", "reason": "p01e2 hold"}, "admin.billing.kyc.override.hold", lambda: ((db.users.find_one({"id": vet}).get("payout_eligibility") or {}).get("admin_hold") or {}).get("active")),
        ("POST", "/api/admin/billing/payouts/backfill", {"account_id": "acct_p01e2", "limit": 5}, "admin.billing.payouts_backfilled", lambda: calls["record_payouts"]),
        ("POST", "/api/admin/billing/resync", {"kind": "subscription", "stripe_id": "sub_p01e2"}, "admin.billing.resync", lambda: calls["resync"]),
        ("POST", "/api/admin/billing/subscriptions/sub_p01e2/resync", {}, "admin.billing.resync", lambda: calls["resync_sub"]),
        ("POST", f"/api/admin/billing/webhook-events/{e_ref}/note", {"note": "SECRET-WEBHOOK-NOTE-p01e2"}, "admin.billing.webhook_event_note", lambda: db.billing_events.find_one({"_id": e_oid}).get("operator_note")),
        ("POST", "/api/admin/retention/recovery/rewrap", {"apply": True, "limit": 1}, "admin.retention.recovery.rewrap", lambda: calls["rewrap"]),
        ("PUT", f"/api/admin/billing/practices/{practice}/fee-tier", {"tier": "standard", "reason": "p01e2"}, "admin.billing.fee_tier.assign", lambda: db.provider_practices.find_one({"id": practice}).get("provider_billing_tier")),
    ]


def test_ae5_every_fail_closed_action_is_refused_before_its_write_and_otherwise_links_intent_to_outcome(actor, actions, monkeypatch):
    calls, table = actions
    real = audit.db.audit_log
    flaky = _Flaky(real)
    monkeypatch.setattr(audit, "db", SimpleNamespace(audit_log=flaky))
    send = {"POST": actor.client.post, "PUT": actor.client.put, "PATCH": actor.client.patch}
    for method, url, body, action, probe in table:
        before_state = probe()
        rows_before = actor.db.audit_log.count_documents({"action": {"$in": [action + ".intent", action]}})
        # (a) the store does not acknowledge: the intent is refused and nothing is written
        flaky.refuse = True
        r = send[method](url, headers=actor.headers, json=body)
        assert r.status_code == 503 and r.json()["detail"]["code"] == "audit_unavailable", (url, r.status_code, r.text[:200])
        assert probe() == before_state, (url, "state changed after a refused intent")
        # (b) the store acknowledges: intent, then the write, then the linked outcome
        flaky.refuse = False
        r = send[method](url, headers=actor.headers, json=body)
        assert r.status_code in (200, 201), (url, r.status_code, r.text[:300])
        assert probe() != before_state, (url, "the action had no effect")
        intents, outcomes = _intent_and_outcome(actor.db, action, rows_before)
        assert len(intents) == 1 and len(outcomes) == 1, (url, len(intents), len(outcomes))
        aid = intents[0]["metadata"]["action_id"]
        assert outcomes[0]["metadata"]["action_id"] == aid and intents[0]["ts"] <= outcomes[0]["ts"], url
        assert outcomes[0]["outcome"] == "success", (url, outcomes[0]["outcome"])
        assert r.json().get("audit_action_id") == aid and r.json().get("audit_outcome") == "success", (url, r.json())
    assert calls["stripe_list"] == 1 and calls["record_payouts"] == 1 and calls["resync"] == 1 and calls["resync_sub"] == 1 and calls["rewrap"] == 1


def test_ae6_an_editor_alias_carries_the_same_audit_id_and_a_retry_repeats_no_effect(actor):
    db = actor.db
    target = uuid.uuid4().hex
    db.barns.insert_one({"id": target, "name": "Before", "status": "active"})
    src = actor.client.get("/api/editor-sources/admin_facility_editor", headers=actor.headers, params={"subject_id": target})
    assert src.status_code == 200, src.text
    envelope = {"request_id": "p01e2-alias-1", "base_version": src.json()["source_version"],
                "context": {"subject_id": target, "source_version": "everyday-editor:v1"}, "data": {"name": "After"}}
    before = db.audit_log.count_documents({"action": {"$in": ["admin.facility.updated.intent", "admin.facility.updated"]}})
    r = actor.client.post("/api/editor-commands/admin_facility_editor/edit", headers=actor.headers, json=envelope)
    assert r.status_code == 200, r.text
    assert db.barns.find_one({"id": target})["name"] == "After"
    intents, outcomes = _intent_and_outcome(db, "admin.facility.updated", before)
    assert len(intents) == 1 and len(outcomes) == 1
    aid = intents[0]["metadata"]["action_id"]
    receipt = r.json()["result"]
    assert receipt.get("audit_action_id") == aid and receipt.get("audit_outcome") == "success", receipt
    # the same request id again: the stored receipt, no second write, no second intent
    again = actor.client.post("/api/editor-commands/admin_facility_editor/edit", headers=actor.headers, json=envelope)
    assert again.status_code == 200 and again.json()["result"].get("audit_action_id") == aid
    assert _intent_and_outcome(db, "admin.facility.updated", before)[0].__len__() == 1


def test_ae7_note_bodies_never_reach_an_audit_row_and_a_facility_edit_records_changed_fields_only(actor, actions):
    calls, table = actions
    for method, url, body, action, probe in table:
        if "SECRET-" not in str(body) and "facilities" not in url:
            continue
        send = {"POST": actor.client.post, "PATCH": actor.client.patch}[method]
        assert send(url, headers=actor.headers, json=body).status_code in (200, 201), url
    text = "\n".join(str(r) for r in actor.db.audit_log.find({}))
    assert "SECRET-NOTE-BODY-p01e2" not in text and "SECRET-WEBHOOK-NOTE-p01e2" not in text
    row = actor.db.audit_log.find_one({"action": "admin.facility.updated"}, sort=[("_id", -1)])
    assert row["metadata"]["changed_fields"] == ["name"] and "After" not in str(row["metadata"])


def test_ae5b_the_starter_reset_is_refused_before_any_effect_with_the_store_up_or_down(actor, monkeypatch):
    """R-487-D06: no writer-enforced boundary exists, so the reset is refused
    after its gates and before any claim, intent or effect."""
    db = actor.db
    monkeypatch.setenv("ALLOW_SEED_ROUTE", "true")
    db.horses.insert_one({"id": "keep-me"})
    for refuse in (False, True):
        flaky = _Flaky(audit.db.audit_log)
        flaky.refuse = refuse
        monkeypatch.setattr(audit, "db", SimpleNamespace(audit_log=flaky))
        r = actor.client.post("/api/seed", headers=actor.headers, json={"confirm": "SEED"})
        assert r.status_code == 409 and r.json()["detail"]["code"] == "starter_reset_unavailable", r.text
        monkeypatch.undo()
        monkeypatch.setenv("ALLOW_SEED_ROUTE", "true")
    assert db.horses.find_one({"id": "keep-me"})
    assert not list(db.audit_log.find({"action": {"$in": ["admin.seed.intent", "admin.seed"]}}))
    attempt = list(db.audit_log.find({"action": "admin.seed.attempt"}))
    assert attempt and attempt[-1]["outcome"] == "denied" and attempt[-1]["status_code"] == 409
