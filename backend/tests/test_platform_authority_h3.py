"""FF-42-R001 H3 (APG-01 P01-H, design note #1673): the 27 rows the matrix's money-action, financial-repair,
financial-policy-and-batch and KYC-and-reminder groups record, decided by `core/platform_authority.py` behind
``IDENTITY_FEATURES=platform_role_matrix``.

With the switch on, each route runs for exactly the roles the matrix lets run it: the founder alone on the money
actions (billing admins stay eligible for a later D-04 delegation, which grants nothing yet), the financial repairs,
the policy changes and the batches; SA BA on the KYC review and KYC reminders; SA PA on the care reminders. With the
switch off, each route runs for exactly the roles it runs for today. Both halves are checked over HTTP, on real MongoDB,
for every platform role, a barn admin with no platform role, and no one.

What "runs" means here: the caller gets past the gate to the handler's next step, its step-up, and is then answered
exactly as the founder is at the same made-up target, in words that are not a gate's; a batch's pass runs once. A
refused caller gets its gate's own status and words, never reaches the step-up or the pass, and every 403 on an audited
router leaves an audited denial. An allowed role without a privileged session is refused by the session check (D-03):
the gate's own, or on the care reminders the step-up's, as today. Each gate asks the table with its own route's key.
The provider fee tier, the barn platform fee and the KYC override and review are also run against seeded targets, so an
allowed caller's write takes effect and a refused caller's leaves the target as it was."""
from __future__ import annotations

import csv
import importlib
import re
import sys
import uuid
from pathlib import Path
from typing import Any, Dict, Optional

import httpx
import pytest
from fastapi import FastAPI, HTTPException

BACKEND = Path(__file__).resolve().parents[1]
for p in (BACKEND, BACKEND / "tests"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from privileged_session_support import proven_verdict, refused_verdict  # noqa: E402
from test_onboarding_recovery_commands import run_db  # noqa: E402
from test_platform_authority_h1 import H1  # noqa: E402
from test_platform_authority_h2 import H2  # noqa: E402

MATRIX = BACKEND.parent / "docs" / "admin_portal" / "APG-01_PERMISSION_MATRIX_D02_D05.csv"
SWITCH = "platform_role_matrix"
PLATFORM = ("super_admin", "platform_admin", "support_admin", "billing_admin", "read_only_auditor")
CODES = {"SA": "super_admin", "PA": "platform_admin", "SUP": "support_admin",
         "BA": "billing_admin", "AUD": "read_only_auditor"}

# The companion document's four H3 change groups (docs/admin_portal/APG-01_PERMISSION_MATRIX_D02_D05.md).
MONEY = (
    "POST /api/admin/billing/subscriptions/{subscription_id}/refund",
    "POST /api/admin/billing/subscriptions/{subscription_id}/void",
    "POST /api/admin/billing/subscriptions/{subscription_id}/credit",
    "POST /api/admin/billing/provider-invoices/{invoice_id}/void",
    "POST /api/admin/billing/provider-invoices/{invoice_id}/refund",
    "POST /api/admin/billing/operations/{operation_id}/reconcile",
)
REPAIR = (
    "POST /api/admin/billing/payouts/backfill",
    "POST /api/admin/billing/resync",
    "POST /api/admin/billing/subscriptions/{subscription_id}/resync",
    "POST /api/admin/billing/kyc/accounts/{kind}/{account_id}/resync",
    "POST /api/admin/billing/invoices/{invoice_id}/checkout-lookup",
    "POST /api/admin/billing/provider-invoices/{invoice_id}/checkout-lookup",  # FF-33-R001 PR 3 (#1714), born enforced
    "POST /api/admin/billing/invoices/{invoice_id}/checkout-settle",  # FF-33-R001, Q33 on #1670: born enforced
    "POST /api/admin/billing/provider-invoices/{invoice_id}/checkout-settle",  # FF-33-R001, Q33 on #1670: born enforced
    "POST /api/admin/billing/invoices/{invoice_id}/checkout-release",  # FF-33-R001 PR 5, Q4 on #1670: born enforced
    "POST /api/admin/billing/provider-invoices/{invoice_id}/checkout-release",  # FF-33-R001 PR 5, Q4: born enforced
    "POST /api/admin/billing/barn-credit/applications/{entry_id}/give-back",
    "POST /api/admin/provider-invoices/run",
    "POST /api/admin/billing/trainer-package-purchases/{purchase_id}/resync",
)
POLICY = (
    "POST /api/admin/billing/dunning/tick",
    "PUT /api/admin/billing/providers/{user_id}/fee-tier",
    "PUT /api/admin/billing/practices/{practice_id}/fee-tier",
    "PUT /api/admin/billing/barns/{barn_id}/platform-fee",
    "POST /api/admin/billing/kyc/accounts/{kind}/{account_id}/override",
)
KYC_AND_REMINDERS = (
    "POST /api/admin/billing/kyc/accounts/{kind}/{account_id}/review",
    "POST /api/admin/billing/kyc/reminders/run",
    "POST /api/admin/care-reminders/run",
)
H3 = MONEY + REPAIR + POLICY + KYC_AND_REMINDERS

# Today's gates, as the code checks them. Every billing action calls `_require_platform_billing_authority` with the
# platform billing set; the provider-invoice and care-reminder batches check their own set, whose `ops_admin` is no
# platform role and never matches; the trainer-package resync checks the billing set itself.
BILLING_GATE = ("super_admin", "platform_admin", "billing_admin")
OPS_GATE = ("super_admin", "platform_admin", "billing_admin", "ops_admin")
PROVIDER_INVOICES_RUN = "POST /api/admin/provider-invoices/run"
CARE_REMINDERS_RUN = "POST /api/admin/care-reminders/run"
TRAINER_RESYNC = "POST /api/admin/billing/trainer-package-purchases/{purchase_id}/resync"
KYC_REVIEW = "POST /api/admin/billing/kyc/accounts/{kind}/{account_id}/review"
KYC_RESYNC = "POST /api/admin/billing/kyc/accounts/{kind}/{account_id}/resync"
KYC_OVERRIDE = "POST /api/admin/billing/kyc/accounts/{kind}/{account_id}/override"

# The batches whose pass the test stands in for, so a run is counted and nothing is sent.
PASSES = {
    "POST /api/admin/billing/dunning/tick": "dunning",
    "POST /api/admin/billing/kyc/reminders/run": "kyc_reminders",
    CARE_REMINDERS_RUN: "care_reminders",
    # The provider-invoice run is counted at its pass's service-plan step; its recurring and reminder steps run for
    # real, on the test database.
    PROVIDER_INVOICES_RUN: "provider_invoices",
}
# The routers whose routes don't audit their own 403s today (APG-00 F-06-4): a refusal there leaves no denial row,
# with the switch on or off. The matrix records their audit as P01-E3's (the provider-invoice run) and P01-E5's (the
# trainer-package resync), after P01-H. H3 doesn't change that.
UNAUDITED = {PROVIDER_INVOICES_RUN, TRAINER_RESYNC}

# A valid body for each route that takes one, so the body is never what refuses a caller.
OPERATION = {"reason": "FF-42-R001 H3 test", "operation_id": "h3-operation-0001"}
BODIES: Dict[str, Optional[Dict[str, Any]]] = {
    MONEY[0]: OPERATION, MONEY[1]: OPERATION, MONEY[2]: {**OPERATION, "amount_cents": 100},
    MONEY[3]: OPERATION, MONEY[4]: OPERATION,
    "POST /api/admin/billing/payouts/backfill": {"account_id": "acct_h3_unknown", "limit": 1},
    "POST /api/admin/billing/resync": {"kind": "not-a-kind", "stripe_id": "h3-unknown"},
    KYC_RESYNC: {"reason": "FF-42-R001 H3 test"},
    "POST /api/admin/billing/invoices/{invoice_id}/checkout-lookup": {"reason": "FF-42-R001 H3 test"},
    "POST /api/admin/billing/provider-invoices/{invoice_id}/checkout-lookup": {"reason": "FF-42-R001 H3 test"},
    "POST /api/admin/billing/invoices/{invoice_id}/checkout-settle": {"reason": "FF-42-R001 H3 test"},
    "POST /api/admin/billing/provider-invoices/{invoice_id}/checkout-settle": {"reason": "FF-42-R001 H3 test"},
    "POST /api/admin/billing/invoices/{invoice_id}/checkout-release": {"reason": "FF-42-R001 H3 test"},
    "POST /api/admin/billing/provider-invoices/{invoice_id}/checkout-release": {"reason": "FF-42-R001 H3 test"},
    "POST /api/admin/billing/barn-credit/applications/{entry_id}/give-back":
        {"reason": "FF-42-R001 H3 test", "evidence_reference": "H3-evidence"},
    "PUT /api/admin/billing/providers/{user_id}/fee-tier": {"tier": "standard", "reason": "FF-42-R001 H3 test"},
    "PUT /api/admin/billing/practices/{practice_id}/fee-tier": {"tier": "standard", "reason": "FF-42-R001 H3 test"},
    "PUT /api/admin/billing/barns/{barn_id}/platform-fee": {"mode": "waived", "reason": "FF-42-R001 H3 test"},
    "POST /api/admin/billing/kyc/accounts/{kind}/{account_id}/override":
        {"action": "hold", "reason": "FF-42-R001 H3 test"},
    KYC_REVIEW: {"outcome": "cleared", "note": "FF-42-R001 H3 test"},
}


def _pa():
    return importlib.import_module("core.platform_authority")


@pytest.fixture(scope="module")
def rows():
    with MATRIX.open(encoding="utf-8", newline="") as fh:
        return {f"{r['method']} {r['path']}": r for r in csv.DictReader(fh)}


def _today(key: str) -> tuple:
    """The role set the route's own gate passes today, as its code lists it."""
    return OPS_GATE if key in (PROVIDER_INVOICES_RUN, CARE_REMINDERS_RUN) else BILLING_GATE


def _codes(text: str) -> frozenset:
    return frozenset(CODES[c] for c in re.findall(r"\b(SA|PA|SUP|BA|AUD)\b", text))


# ---------------------------------------------------------------- the table


def test_h3_enforces_exactly_its_27_rows():
    pa = _pa()
    assert len(H3) == 27 and len(set(H3)) == 27
    assert set(pa.H3) == set(H3) and not set(H3) & (set(H1) | set(H2))
    assert set(pa.ENFORCED) == set(H1) | set(H2) | set(H3)  # H1, H2 and H3 together
    # ... they are the companion document's money, repair, policy-and-batch and KYC-and-reminder groups ...
    table = MATRIX.with_suffix(".md").read_text(encoding="utf-8")
    groups, every = {}, set()
    in_changes = False
    for line in table.splitlines():
        if line.startswith("| Group | Change | Routes |"):
            in_changes = True
            continue
        if in_changes and not line.startswith("|"):
            break
        cells = [c.strip() for c in line.split("|")]
        if not in_changes or len(cells) < 4 or cells[1].startswith(("---", "**Total**")):
            continue
        routes = set(re.findall(r"`((?:GET|POST|PUT|PATCH|DELETE) /api/[^`]+)`", cells[-2]))
        every |= routes
        if cells[1].startswith(("Money actions", "Financial repair", "Financial policy and batches",
                                "KYC and reminders")):
            groups[cells[1]] = routes
    assert len(groups) == 4
    assert set().union(*groups.values()) == set(H3)
    # ... and with them the switch decides every one of the change table's 69 rows.
    assert len(every) == 69 and every == set(pa.ENFORCED)


def test_an_eligible_role_runs_nothing_until_a_delegation_exists(monkeypatch):
    """D-04: billing admins are eligible on the money actions, and platform and billing admins on ten repairs (the
    two billing resyncs, the KYC resync, both checkout lookups, settles and releases, and the barn-credit give-back),
    for a later recorded delegation (ADM-031). No delegation exists, so with the switch on none of them runs the
    route."""
    pa = _pa()
    monkeypatch.setenv("IDENTITY_FEATURES", SWITCH)
    for key in MONEY:
        assert pa.AUTHORITY[key].execute == frozenset({"super_admin"}), key
        assert "billing_admin" in pa.AUTHORITY[key].eligible, key
    repairs = {key for key in H3 if {"platform_admin", "billing_admin"} <= set(pa.AUTHORITY[key].eligible)}
    assert len(repairs) == 10 and {
        "POST /api/admin/billing/invoices/{invoice_id}/checkout-settle",
        "POST /api/admin/billing/provider-invoices/{invoice_id}/checkout-settle",
        "POST /api/admin/billing/invoices/{invoice_id}/checkout-release",
        "POST /api/admin/billing/provider-invoices/{invoice_id}/checkout-release"} <= repairs, sorted(repairs)
    for key in H3:
        entry = pa.AUTHORITY[key]
        assert pa.roles(key, BILLING_GATE) == tuple(sorted(entry.execute)), key
        assert not set(pa.roles(key, BILLING_GATE)) & set(entry.eligible), key


def test_the_kyc_review_and_reminders_keep_billing_admins_and_the_care_reminders_keep_platform_admins():
    pa = _pa()
    for key in KYC_AND_REMINDERS[:2]:
        assert pa.target(key) == ("billing_admin", "super_admin"), key
    assert pa.target(CARE_REMINDERS_RUN) == ("platform_admin", "super_admin")
    for key in MONEY + REPAIR + POLICY:
        assert pa.target(key) == ("super_admin",), key


def test_roles_follow_the_switch(monkeypatch):
    pa = _pa()
    monkeypatch.delenv("IDENTITY_FEATURES", raising=False)
    assert pa.roles(CARE_REMINDERS_RUN, OPS_GATE) == OPS_GATE  # today's set, exactly as the route passes it
    assert pa.roles(MONEY[0], BILLING_GATE) == BILLING_GATE
    monkeypatch.setenv("IDENTITY_FEATURES", SWITCH)
    assert pa.roles(CARE_REMINDERS_RUN, OPS_GATE) == ("platform_admin", "super_admin")
    assert pa.roles(MONEY[0], BILLING_GATE) == ("super_admin",)


def test_today_s_gates_are_the_roles_the_matrix_records(rows):
    for key in H3:
        current = rows[key]["current_allowed"]
        assert _codes(current.split("(")[0]) == frozenset(_today(key)) - {"ops_admin"}, key
        # The two batches that list ops_admin: the matrix records that it never matches, and it is no platform role.
        assert ("ops_admin" in _today(key)) == ("ops_admin" in current), key
    assert "ops_admin" not in PLATFORM


# ---------------------------------------------------------------- the routes, over HTTP


class _Who:
    user: Optional[Dict[str, Any]] = None


def _user(platform_role: Optional[str], *, barn_admin: bool, n: int) -> Dict[str, Any]:
    u = {"id": f"caller-{n}", "email": f"caller-{n}@fixtures.equinesync.invalid", "full_name": f"Caller {n}",
         "role": "admin" if barn_admin else "horse_owner", "barn_id": "home-barn",
         "account_status": "active", "role_status": "active", "birthdate": "1980-01-01"}
    if platform_role:
        u["platform_role"] = platform_role
        u["_privileged_session"] = proven_verdict()
    return u


def _cases(key: str, on: bool):
    """(platform role, barn admin, should run) for every platform role, a barn admin with no platform role, and no
    one. With the switch on, each platform role is also called holding the barn role admin, which must not change
    the matrix's answer."""
    run = _pa().AUTHORITY[key].execute if on else frozenset(_today(key))
    states = (False, True) if on else (False,)
    out = [(platform_role, barn, platform_role in run) for platform_role in PLATFORM for barn in states]
    out.append((None, True, False))  # a barn admin is not a platform role
    out.append(("nobody", False, False))
    return out


def _refusal(key: str, on: bool, user: Optional[Dict[str, Any]]):
    """The status and detail the route's gate answers a refused caller with, as its own code words them."""
    if user is None:
        return 401, "Not authenticated"
    if key in (PROVIDER_INVOICES_RUN, CARE_REMINDERS_RUN):
        return 403, "Platform authority required."
    roles = tuple(sorted(_pa().AUTHORITY[key].execute)) if on else BILLING_GATE
    return 403, f"Platform billing authority required ({', '.join(roles)})."


GATE_WORDS = ("Platform billing authority required", "Platform authority required", "Platform role required: ",
              "Platform admin access required", "Not authenticated")


def _is_gate(detail) -> bool:
    text = detail.get("message") if isinstance(detail, dict) else detail
    return isinstance(text, str) and text.startswith(GATE_WORDS)


def _app(db, who: _Who):
    from routes import admin_billing_actions, provider_care_reminders, service_provider_payments
    from routes import trainer_billing_packages

    async def current():
        if who.user is None:
            raise HTTPException(401, "Not authenticated")
        return dict(who.user)

    app = FastAPI()
    for module in (admin_billing_actions, service_provider_payments, trainer_billing_packages,
                   provider_care_reminders):
        app.include_router(module.build_router(db=db, get_current_user=current), prefix="/api")
    return app


def _path(key: str, ids: Optional[Dict[str, str]] = None) -> str:
    """The route's path at made-up ids, or at the given ones. A KYC account is an individual's."""
    ids = {"kind": "individual", **(ids or {})}
    return re.sub(r"\{(\w+)\}", lambda m: ids.get(m.group(1), f"h3-unknown-{m.group(1)}"), key.split(" ", 1)[1])


async def _call(c, key: str, ids: Optional[Dict[str, str]] = None, body: Any = "default"):
    method = key.split(" ", 1)[0]
    if body == "default":
        body = BODIES.get(key)
    # a key of its own for each call: the fee and KYC writes need one (core/admin_action_claims.py); the rest ignore it
    return await c.request(method, _path(key, ids), json=body, headers={"Idempotency-Key": f"h3-{uuid.uuid4().hex}"})


def _detail(response):
    try:
        return response.json().get("detail")
    except ValueError:
        return None


def _patch(monkeypatch, seen):
    """Audit rows, the step-up and the batches' passes, recorded."""
    from core import privileged_session, provider_care_reminders, provider_kyc, service_plan_invoices
    from routes import admin_billing_actions

    async def record(**kwargs):
        seen["records"].append(kwargs)

    async def record_required(**kwargs):
        seen["records"].append(kwargs)
        return {"id": f"audit-{len(seen['records'])}", **kwargs}

    def record_denial(user, capability, message):  # a platform gate's own row (core.permissions)
        seen["denials"].append(("gate", message))

    async def record_denial_awaited(*args, **kwargs):  # AuditedRoute's row for the 403 it answers
        seen["denials"].append(("route", kwargs.get("message")))

    step_up = privileged_session.enforce_step_up

    def enforce_step_up(user, *args, **kwargs):
        seen["step_ups"].append(user.get("id"))
        return step_up(user, *args, **kwargs)

    def stand_in(name):
        async def run(*args, **kwargs):
            seen["passes"].append(name)
            return {"stats": {"ran": 1}}
        return run

    def service_plans_enabled():  # the provider-invoice pass's service-plan step: counted, and the plans left off
        seen["passes"].append("provider_invoices")
        return False

    monkeypatch.setattr("core.audit.record", record)
    monkeypatch.setattr("core.audit.record_required", record_required)
    monkeypatch.setattr("core.audit.record_denial", record_denial)
    monkeypatch.setattr("core.audit.record_denial_awaited", record_denial_awaited)
    monkeypatch.setattr(privileged_session, "enforce_step_up", enforce_step_up)
    monkeypatch.setattr(admin_billing_actions, "run_dunning_tick", stand_in("dunning"))
    monkeypatch.setattr(provider_kyc, "run_provider_kyc_reminder_tick", stand_in("kyc_reminders"))
    monkeypatch.setattr(provider_care_reminders, "run_reminder_pass", stand_in("care_reminders"))
    monkeypatch.setattr(service_plan_invoices, "enabled", service_plans_enabled)


def _switch(monkeypatch, on: bool):
    if on:
        monkeypatch.setenv("IDENTITY_FEATURES", SWITCH)
    else:
        monkeypatch.delenv("IDENTITY_FEATURES", raising=False)


def _label(platform_role, barn_admin) -> str:
    return {"nobody": "no one", None: "barn admin"}.get(platform_role, platform_role) + (
        " + barn admin" if barn_admin and platform_role not in (None, "nobody") else "")


@pytest.mark.requires_mongo
@pytest.mark.parametrize("on", [False, True], ids=["switch_off", "switch_on"])
@pytest.mark.parametrize("key", H3)
def test_each_h3_route_runs_for_exactly_its_roles(_require_mongo, monkeypatch, key, on):
    """Each caller the route should serve reaches the handler's next step and is answered as the founder is; each
    other is refused by its gate, with the gate's own status and words, before the step-up or any pass, and every 403
    on an audited router leaves an audited denial."""
    _switch(monkeypatch, on)
    seen = {"records": [], "denials": [], "step_ups": [], "passes": []}
    _patch(monkeypatch, seen)
    has_step_up = key != KYC_REVIEW  # the KYC review is a verdict only and asks for no step-up (D-03)
    wrong = []

    async def check(db):
        who = _Who()
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=_app(db, who)), base_url="http://test") as c:
            who.user = _user("super_admin", barn_admin=False, n=0)
            await db.users.insert_one(dict(who.user))
            r = await _call(c, key)
            founder = (r.status_code, _detail(r))
            assert not _is_gate(founder[1]), ("the founder is refused by the gate", founder)
            for n, (platform_role, barn_admin, should_run) in enumerate(_cases(key, on), start=1):
                user = None if platform_role == "nobody" else _user(platform_role, barn_admin=barn_admin, n=n)
                if user:
                    await db.users.insert_one(dict(user))
                who.user = user
                step_ups, passes, denials = len(seen["step_ups"]), len(seen["passes"]), len(seen["denials"])
                r = await _call(c, key)
                got = (r.status_code, _detail(r))
                label = _label(platform_role, barn_admin)
                reached = seen["step_ups"][step_ups:] == [user["id"]] if (user and has_step_up) else None
                ran_pass = seen["passes"][passes:]
                if should_run:
                    if got != founder or _is_gate(got[1]):
                        wrong.append((label, "should be answered as the founder is", founder, "got", got))
                    elif has_step_up and not reached:
                        wrong.append((label, "should reach the step-up", seen["step_ups"][step_ups:]))
                    elif key in PASSES and ran_pass != [PASSES[key]]:
                        wrong.append((label, "should run the pass once", ran_pass))
                    continue
                want = _refusal(key, on, user)
                if got != want:
                    wrong.append((label, "refused as", want, "got", got))
                elif seen["step_ups"][step_ups:] or ran_pass:
                    wrong.append((label, "refused, but reached the step-up or ran the pass"))
                elif r.status_code == 403 and key not in UNAUDITED and len(seen["denials"]) == denials:
                    wrong.append((label, "refused without an audited denial", got))

    run_db(check)
    assert not wrong, wrong


# ---------------------------------------------------------------- the writes, on seeded targets


async def _seed(db, key: str, n: int) -> Dict[str, str]:
    """A fresh target the write can act on, as the route's ids."""
    if "/providers/{user_id}/fee-tier" in key:
        await db.users.insert_one({"id": f"trainer-{n}", "role": "trainer", "full_name": f"Trainer {n}",
                                   "email": f"trainer-{n}@fixtures.equinesync.invalid"})
        return {"user_id": f"trainer-{n}"}
    if "/platform-fee" in key:
        await db.barns.insert_one({"id": f"barn-{n}", "name": f"Barn {n}", "status": "active"})
        return {"barn_id": f"barn-{n}"}
    await db.users.insert_one({"id": f"trainer-{n}", "role": "trainer", "full_name": f"Trainer {n}",
                               "email": f"trainer-{n}@fixtures.equinesync.invalid",
                               "stripe_connect_account_id": f"acct_h3_{n:04d}"})
    return {"kind": "individual", "account_id": f"trainer-{n}"}


async def _state(db, key: str, ids: Dict[str, str]):
    """What the write changes on its target."""
    if "/fee-tier" in key:
        return (await db.users.find_one({"id": ids["user_id"]}, {"_id": 0}) or {}).get("provider_billing_tier")
    if "/platform-fee" in key:
        from core import barn_platform_fee
        row = await db.barns.find_one({"id": ids["barn_id"]}, {"_id": 0}) or {}
        return row.get(barn_platform_fee.POLICY_FIELD)
    if key == KYC_REVIEW:
        return await db.provider_kyc_reviews.count_documents({"user_id": ids["account_id"]})
    row = await db.users.find_one({"id": ids["account_id"]}, {"_id": 0}) or {}
    return (row.get("payout_eligibility") or {}).get("admin_hold")


WRITES = ("PUT /api/admin/billing/providers/{user_id}/fee-tier", "PUT /api/admin/billing/barns/{barn_id}/platform-fee",
          "POST /api/admin/billing/kyc/accounts/{kind}/{account_id}/override", KYC_REVIEW)


@pytest.mark.requires_mongo
@pytest.mark.parametrize("on", [False, True], ids=["switch_off", "switch_on"])
@pytest.mark.parametrize("key", WRITES)
def test_a_policy_or_kyc_write_takes_effect_for_exactly_its_roles(_require_mongo, monkeypatch, key, on):
    """An allowed caller's write answers 200 and changes its target. A refused caller's is refused by sign-in (no one)
    or by the gate, in its own status and words, never reaches the step-up, and changes nothing. The effect is read
    from the target, not from the answer. Until #1734 these four handlers answered 500 after their write on real
    MongoDB, because each returned the rows it had inserted (the ledger row, and the KYC review its review row too),
    which the driver had stamped with an ObjectId `_id`. `test_admin_billing_writes_answer_their_row.py` checks each
    answer's ledger row (and review row) and that it carries no `_id`."""
    _switch(monkeypatch, on)
    seen = {"records": [], "denials": [], "step_ups": [], "passes": []}
    _patch(monkeypatch, seen)
    wrong = []

    async def check(db):
        who = _Who()
        transport = httpx.ASGITransport(app=_app(db, who), raise_app_exceptions=False)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
            for n, (platform_role, barn_admin, should_run) in enumerate(_cases(key, on), start=1):
                user = None if platform_role == "nobody" else _user(platform_role, barn_admin=barn_admin, n=n)
                if user:
                    await db.users.insert_one(dict(user))
                who.user = user
                ids = await _seed(db, key, n)
                before = await _state(db, key, ids)
                step_ups = len(seen["step_ups"])
                r = await _call(c, key, ids)
                after = await _state(db, key, ids)
                label = _label(platform_role, barn_admin)
                if should_run and (r.status_code != 200 or after == before):
                    wrong.append((label, "should take effect", r.status_code, r.text[:200], before, after))
                elif not should_run and ((r.status_code, _detail(r)) != _refusal(key, on, user)
                                         or len(seen["step_ups"]) != step_ups or after != before):
                    wrong.append((label, "refused, but", r.status_code, _detail(r), before, after))

    run_db(check)
    assert not wrong, wrong


# ---------------------------------------------------------------- what the portal offers


@pytest.mark.requires_mongo
@pytest.mark.parametrize("on", [False, True], ids=["switch_off", "switch_on"])
def test_the_kyc_detail_offers_the_resync_only_to_a_reader_who_may_run_it(_require_mongo, monkeypatch, on):
    """The detail's `resync_enabled` is what the billing page reads to show "Read this account again from Stripe".
    It is true only while FINANCE_FEATURES=connect_resync is on and the reader passes the resync's own gate, so no
    reader is offered a resync the server refuses. With the switch off that is every reader, as today."""
    _switch(monkeypatch, on)
    seen = {"records": [], "denials": [], "step_ups": [], "passes": []}
    _patch(monkeypatch, seen)
    pa = _pa()
    may_resync = pa.AUTHORITY[KYC_RESYNC].execute if on else frozenset(BILLING_GATE)
    readers = pa.AUTHORITY["GET /api/admin/billing/kyc/accounts/{kind}/{account_id}"].execute if on \
        else frozenset(BILLING_GATE)
    wrong = []

    async def check(db):
        who = _Who()
        ids = await _seed(db, KYC_RESYNC, 0)
        path = _path("GET /api/admin/billing/kyc/accounts/{kind}/{account_id}", ids)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=_app(db, who)), base_url="http://test") as c:
            for feature in ("connect_resync", ""):
                monkeypatch.setenv("FINANCE_FEATURES", feature)
                for n, role in enumerate(sorted(readers), start=1):
                    who.user = _user(role, barn_admin=False, n=n)
                    r = await c.get(path)
                    if r.status_code != 200:
                        wrong.append((role, feature, "can't read the detail", r.status_code, r.text[:200]))
                        continue
                    want = bool(feature) and role in may_resync
                    if r.json().get("resync_enabled") is not want:
                        wrong.append((role, feature or "feature off", "resync_enabled", r.json().get("resync_enabled"),
                                      "want", want))

    run_db(check)
    assert not wrong, wrong


@pytest.mark.requires_mongo
@pytest.mark.parametrize("on", [False, True], ids=["switch_off", "switch_on"])
def test_the_kyc_detail_offers_a_hold_only_to_a_reader_who_may_place_one(_require_mongo, monkeypatch, on):
    """The detail's `override_enabled` is what the billing page reads to show "Hold on new payments". It is true only
    for a reader who passes the override's own gate, whatever the resync's switch says, so nobody is offered a hold or
    a lift the server refuses."""
    _switch(monkeypatch, on)
    seen = {"records": [], "denials": [], "step_ups": [], "passes": []}
    _patch(monkeypatch, seen)
    pa = _pa()
    may_hold = pa.AUTHORITY[KYC_OVERRIDE].execute if on else frozenset(BILLING_GATE)
    readers = pa.AUTHORITY["GET /api/admin/billing/kyc/accounts/{kind}/{account_id}"].execute if on \
        else frozenset(BILLING_GATE)
    assert not on or readers - may_hold, "with the switch on, some readers may not place a hold"
    answers = {}

    async def check(db):
        who = _Who()
        ids = await _seed(db, KYC_OVERRIDE, 0)
        path = _path("GET /api/admin/billing/kyc/accounts/{kind}/{account_id}", ids)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=_app(db, who)), base_url="http://test") as c:
            for feature in ("connect_resync", ""):
                monkeypatch.setenv("FINANCE_FEATURES", feature)
                for n, role in enumerate(sorted(readers), start=1):
                    who.user = _user(role, barn_admin=False, n=n)
                    r = await c.get(path)
                    answers[role, feature] = r.json().get("override_enabled") if r.status_code == 200 else r.text[:200]

    run_db(check)
    assert answers == {(role, feature): role in may_hold for role in readers for feature in ("connect_resync", "")}


@pytest.mark.requires_mongo
@pytest.mark.parametrize("on", [False, True], ids=["switch_off", "switch_on"])
def test_what_the_kyc_detail_offers_is_what_the_override_route_does(_require_mongo, monkeypatch, on):
    """Every platform role that can read the detail then sends a hold itself. The flag must match what the route
    answered, whatever the table says, so the two cannot come to ask different rules."""
    _offered_is_done(monkeypatch, on, KYC_OVERRIDE, "override_enabled")


@pytest.mark.requires_mongo
@pytest.mark.parametrize("on", [False, True], ids=["switch_off", "switch_on"])
def test_what_the_kyc_detail_offers_is_what_the_review_route_does(_require_mongo, monkeypatch, on):
    """The same for `review_enabled`, which the billing page reads to show "Record a review". With the switch on a
    billing admin may record a review and not place a hold, so a flag that asked the override's rule is caught here."""
    offered = _offered_is_done(monkeypatch, on, KYC_REVIEW, "review_enabled")
    assert offered["billing_admin", False] is True


def _offered_is_done(monkeypatch, on, key, flag):
    _switch(monkeypatch, on)
    seen = {"records": [], "denials": [], "step_ups": [], "passes": []}
    _patch(monkeypatch, seen)
    detail, offered, did = "GET /api/admin/billing/kyc/accounts/{kind}/{account_id}", {}, {}

    async def check(db):
        who = _Who()
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=_app(db, who)), base_url="http://test") as c:
            for n, (role, barn_admin, _) in enumerate(_cases(key, on), start=1):
                if role in (None, "nobody"):
                    continue
                who.user = _user(role, barn_admin=barn_admin, n=n)
                await db.users.insert_one(dict(who.user))
                ids = await _seed(db, key, n)
                read = await c.get(_path(detail, ids))
                if read.status_code != 200:
                    continue
                r = await _call(c, key, ids)
                held = await _state(db, key, ids)
                offered[role, barn_admin] = read.json().get(flag)
                did[role, barn_admin] = (r.status_code, bool(held))

    run_db(check)
    readers = _pa().AUTHORITY[detail].execute if on else frozenset(BILLING_GATE)
    assert {role for role, _ in offered} == set(readers), "a role that reads the detail was not compared"
    assert True in offered.values(), "no reader is offered it, so this compares nothing"
    assert did == {who_: (200, True) if offer is True else (403, False) for who_, offer in offered.items()}
    assert not on or False in offered.values(), "with the switch on, some readers may not do it"
    return offered


# ---------------------------------------------------------------- the session, the keys and the minor check


SESSIONS = (("no privileged session", None, "no_verdict"), ("a revoked one", "revoked", "revoked"))


@pytest.mark.requires_mongo
@pytest.mark.parametrize("on", [False, True], ids=["switch_off", "switch_on"])
@pytest.mark.parametrize("key", H3)
def test_each_h3_gate_still_asks_for_the_privileged_session(_require_mongo, monkeypatch, key, on):
    """D-03: a role the route lets run it is still refused without an ok privileged session, by the session check, with
    its status, words and code, a denial row of its own, and no pass run. On every route but the care reminders that
    refusal comes from the gate, before the step-up is asked; the care-reminder run checks the session inside its
    step-up, as it does today."""
    from core.privileged_session import HEADER, REFUSALS

    _switch(monkeypatch, on)
    seen = {"records": [], "denials": [], "step_ups": [], "passes": []}
    _patch(monkeypatch, seen)
    run = sorted(_pa().AUTHORITY[key].execute if on else frozenset(_today(key)) - {"ops_admin"})
    wrong = []

    async def check(db):
        who = _Who()
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=_app(db, who)), base_url="http://test") as c:
            for n, (role, (label, state, code)) in enumerate(((r, s) for r in run for s in SESSIONS), start=1):
                user = _user(role, barn_admin=False, n=n)
                if state is None:
                    user.pop("_privileged_session")
                else:
                    user["_privileged_session"] = refused_verdict(state)
                await db.users.insert_one(dict(user))
                who.user = user
                step_ups, passes, denials = len(seen["step_ups"]), len(seen["passes"]), len(seen["denials"])
                r = await _call(c, key)
                got = (r.status_code, _detail(r), r.headers.get(HEADER))
                want = (REFUSALS[code][0], REFUSALS[code][1], code)
                if got != want:
                    wrong.append((role, label, "refused as", want, "got", got))
                elif seen["passes"][passes:]:
                    wrong.append((role, label, "refused, but the pass ran"))
                elif key != CARE_REMINDERS_RUN and seen["step_ups"][step_ups:]:
                    wrong.append((role, label, "refused only at the step-up, not by the gate"))
                elif not any(kind == "gate" and str(message).endswith(f"[{code}]")
                             for kind, message in seen["denials"][denials:]):
                    wrong.append((role, label, "refused without the session check's own denial row"))

    run_db(check)
    assert not wrong, wrong


ROUTE_FILES = ("routes/admin_billing_actions.py", "routes/service_provider_payments.py",
               "routes/trainer_billing_packages.py", "routes/provider_care_reminders.py")
# The H3 keys a handler other than their own asks: the KYC detail's resync_enabled asks the resync's gate, its
# override_enabled the override's and its review_enabled the review's.
OTHER_ASKERS = {KYC_RESYNC: {"GET /api/admin/billing/kyc/accounts/{kind}/{account_id}"},
                KYC_OVERRIDE: {"GET /api/admin/billing/kyc/accounts/{kind}/{account_id}"},
                KYC_REVIEW: {"GET /api/admin/billing/kyc/accounts/{kind}/{account_id}"}}


def _asked_keys(handler) -> set:
    """The table keys a handler's own calls ask with: ``_require_billing_action(user, key)`` and
    ``platform_authority.roles(key, ...)``, positional or by keyword, read from the syntax tree (so a comment or the
    spacing can't stand in for a call)."""
    import ast

    keys = set()
    for node in ast.walk(handler):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        if isinstance(func, ast.Name) and func.id == "_require_billing_action":
            position, name = 1, "key"
        elif (isinstance(func, ast.Attribute) and func.attr == "roles" and isinstance(func.value, ast.Name)
              and func.value.id == "platform_authority"):
            position, name = 0, "key"
        else:
            continue
        arg = node.args[position] if len(node.args) > position else next(
            (k.value for k in node.keywords if k.arg == name), None)
        keys.add(arg.value if isinstance(arg, ast.Constant) and isinstance(arg.value, str)
                 else f"<not a literal: {ast.dump(arg) if arg is not None else None}>")
    return keys


_METHODS = ("GET ", "POST ", "PUT ", "PATCH ", "DELETE ")


def _is_route(fn) -> Optional[str]:
    """``METHOD /api/path`` for a function decorated ``@router.<method>(path)``, else None."""
    import ast

    for deco in fn.decorator_list:
        if (isinstance(deco, ast.Call) and isinstance(deco.func, ast.Attribute)
                and isinstance(deco.func.value, ast.Name) and deco.func.value.id == "router"
                and deco.func.attr in ("get", "post", "put", "patch", "delete") and deco.args
                and isinstance(deco.args[0], ast.Constant)):
            return f"{deco.func.attr.upper()} /api{deco.args[0].value}"
    return None


def test_each_h3_route_asks_the_table_with_its_own_key():
    """Rows with the same roles today (refund and void, say) would hide a gate wired to the wrong key until one row
    changed, or a delegation named one of them; so each key must be asked by its own route's handler, read from the
    source's syntax tree: each function decorated ``@router.<method>(path)`` and the calls inside it."""
    import ast

    asked: Dict[str, set] = {}
    for rel in ROUTE_FILES:
        tree = ast.parse((BACKEND / rel).read_text(encoding="utf-8"))
        for fn in ast.walk(tree):
            route = _is_route(fn) if isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)) else None
            if route:
                for key in _asked_keys(fn):
                    asked.setdefault(key, set()).add(route)
        # A call that asks with a literal key anywhere outside a route handler (a shared helper asking on a handler's
        # behalf) would hide which route it gates: only the helpers that take the key as a parameter may ask.
        inside = {id(call) for fn in ast.walk(tree) if isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef))
                  and _is_route(fn) for call in ast.walk(fn) if isinstance(call, ast.Call)}
        outside = sorted(f"{rel}:{call.lineno}" for call in ast.walk(tree) if isinstance(call, ast.Call)
                         and id(call) not in inside and any(k.startswith(_METHODS) for k in _asked_keys(call)))
        assert not outside, outside
    wrong = {key: sorted(asked.get(key, set())) for key in H3
             if asked.get(key, set()) != {key} | OTHER_ASKERS.get(key, set())}
    assert not wrong, wrong
    # Nothing asks with a key that isn't a literal, or that isn't a row the switch decides.
    assert not {key for key in asked if not key.startswith(_METHODS)}, asked
    assert set(asked) <= set(_pa().ENFORCED), sorted(set(asked) - set(_pa().ENFORCED))


MINOR_CHECKED = (PROVIDER_INVOICES_RUN, TRAINER_RESYNC)


@pytest.mark.requires_mongo
@pytest.mark.parametrize("on", [False, True], ids=["switch_off", "switch_on"])
@pytest.mark.parametrize("key", MINOR_CHECKED)
def test_a_minor_is_refused_by_the_billing_check_before_the_role_gate(_require_mongo, monkeypatch, key, on):
    """The two routes that check for a minor account do it first, as today: a minor is told billing isn't available,
    whether or not they hold a role the gate lets in, never a gate's words."""
    from core.billing_access import REFUSAL

    _switch(monkeypatch, on)
    seen = {"records": [], "denials": [], "step_ups": [], "passes": []}
    _patch(monkeypatch, seen)
    wrong = []

    async def check(db):
        who = _Who()
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=_app(db, who)), base_url="http://test") as c:
            for n, role in enumerate((None, "support_admin", "super_admin"), start=1):
                user = {**_user(role, barn_admin=False, n=n), "minor_status": "minor"}
                await db.users.insert_one(dict(user))
                who.user = user
                passes = len(seen["passes"])
                r = await _call(c, key)
                if (r.status_code, _detail(r)) != (403, REFUSAL) or seen["passes"][passes:]:
                    wrong.append((role or "no platform role", r.status_code, _detail(r)))

    run_db(check)
    assert not wrong, wrong
