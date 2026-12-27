"""A free period on every path the paywall gate answers, through the real app (core/free_periods.py; the design's R9).

The gate asks one of four things (core/paywall_gate.py): ``payment_required``, ``has_paid``, ``workspace_has_paid``
and ``barn_payment_required``. Each path below is checked one second before a free period's end, at it, and one
second after: in force before, over at the instant itself. The free period is given through the admin route, over
the app's own database, with the clock pinned (``core.free_periods.now``).

What each path is, and where it asks:
- a product router behind the facility gate and a read without it (core/tenancy.py), and a write (POST /api/horses);
- what ``/auth/me`` tells the app (routes/auth.py: ``payment_required`` and ``barn_plan_required``);
- creating a barn, by its route (routes/barn_joining.py) and by the editor command
  (core/transition_editor_commands.py);
- the barn rule for a barn made by sign-up, its creator and a second manager, and Checkout's refusal of a plan that
  is not a barn's while the rule refuses (``barn_checkout_refuses_tier``, routes/subscriptions.py);
- a limited trial's conversion (core/limited_trial.py ``converted_for``) and the outbound-invite limit for a workspace
  that never paid (core/outbound_invites.py ``_caps``).
routes/billing_responsibilities.py and routes/service_provider_payments.py ask ``payment_required`` itself, which the
first three paths answer.

Slice 1b (decision 2, 15 Dec 2026): with FINANCE_FEATURES=free_period on, as here, a workspace the gate refuses whose
last plan was a free period that ended unpaid is read-only after the end, not locked (``_read_only``).
tests/test_free_period_read_only.py has the switch-off case, what a read-only workspace may still do, the way out, and
the admin's note for a workspace the gate does not cover.

The clock is pinned in each test's body (``_pin``), not by a fixture, so a pinning that fails fails the test rather
than erroring its set-up. The module itself imports core.paywall_gate, which imports core.free_periods: without it,
collection stops.
"""
from __future__ import annotations

import importlib
from datetime import datetime, timedelta, timezone

import pytest

from core import paywall_gate as gate
from core.billing_workspace import personal_workspace_id
from test_paywall_gate import PRODUCT, _signup
from test_paywall_gate_roles import (READ_WITHOUT_THE_FACILITY_GATE, _joins, _let_in, _me, _refused, _switch)

NOW = datetime(2026, 12, 14, 12, 0, tzinfo=timezone.utc)
END = datetime(2027, 3, 1, 17, 0, tzinfo=timezone.utc)
SECOND = timedelta(seconds=1)
WHY = "Pilot facility, free through the spring"
WHEN = [(-SECOND, True), (timedelta(0), False), (SECOND, False)]
WHEN_IDS = ["a_second_before", "at_the_end", "a_second_after"]
BARN = {"name": "Oak Hill", "facility_type": "boarding"}


def fp():
    return importlib.import_module("core.free_periods")


def stored(instant: datetime) -> str:
    return instant.astimezone(timezone.utc).isoformat(timespec="microseconds")


class Clock:
    def __init__(self, at: datetime):
        self.at = at

    def __call__(self) -> datetime:
        return self.at


@pytest.fixture(autouse=True)
def _no_inherited_billing_origins(monkeypatch):
    """_past_the_gate knows checkout got past the gate by the origin allow-list's 400, and that list is read from four
    settings (routes/subscriptions._allowed_origins). A local backend/.env copied from .env.example names
    http://localhost:3000, which is where the test's checkout says it comes from, so an inherited one let checkout past
    the origin check (CodeRabbit on #1981). Each test here starts with the list CI has: the test suite's own backend
    URL (conftest's default) and nothing else. test_free_period_read_only.py imports this for its checkout test."""
    from conftest import DEFAULT_BACKEND_URL
    for name in ("APP_BASE_URL", "FRONTEND_URL", "ALLOWED_BILLING_ORIGINS"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("REACT_APP_BACKEND_URL", DEFAULT_BACKEND_URL)


def _pin(monkeypatch):
    """The free-period routes are switched on and the clock is pinned; the paywall gate reads the same clock. Called
    in the test's body, not as a fixture, so a missing module fails the test rather than erroring its set-up."""
    monkeypatch.setenv("FINANCE_FEATURES", "free_period")
    pinned = Clock(NOW)
    monkeypatch.setattr(fp(), "now", pinned)
    return pinned


def _office(client, method, path, body=None):
    """The test's platform administrator, on the app's own admin billing router over the app's own database."""
    import httpx
    from fastapi import FastAPI
    from core.db import db as app_db
    from privileged_session_support import proven_verdict
    from routes.admin_billing_actions import build_router

    admin = {"id": "free-period-test-administrator", "role": "admin", "barn_id": "hq",
             "platform_role": "super_admin", "_privileged_session": proven_verdict()}

    async def current():
        return dict(admin)

    async def call():
        office = FastAPI()
        office.include_router(build_router(db=app_db, get_current_user=current), prefix="/api")
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=office), base_url="http://office") as api:
            answer = await api.request(method, path, json=body)
            return answer.status_code, answer.json()

    return client.portal.call(call)


def _give(client, **body):
    status, answer = _office(client, "POST", "/api/admin/billing/free-periods",
                             {"reason": WHY, "ends_at": stored(END), **body})
    assert status == 200, answer
    return answer["free_period"]


def _horse(client, headers):
    return client.post("/api/horses", json={"name": "Hay"}, headers=headers).status_code


def _let_in_on_their_own_account(client, headers):
    """In their own workspace the barn rule does not read them: ``barn_plan_required`` is always False there."""
    return (client.get(PRODUCT, headers=headers).status_code != 402
            and client.get(READ_WITHOUT_THE_FACILITY_GATE, headers=headers).status_code != 402
            and _horse(client, headers) != 402 and _me(client, headers) == (False, False))


def _refused_on_their_own_account(client, headers):
    behind = client.get(PRODUCT, headers=headers)
    return (behind.status_code == 402 and behind.json()["detail"] == gate.DETAIL
            and client.get(READ_WITHOUT_THE_FACILITY_GATE, headers=headers).status_code == 402
            and _horse(client, headers) == 402 and _me(client, headers) == (True, False))


# Slice 1b (decision 2, 15 Dec 2026): once a free period has ended unpaid, the workspace is read-only, not locked.
READ_ONLY_WORDS = "Your free period has ended. This workspace is read-only until you choose a plan."
READ_ONLY_CODE = "free_period_read_only"


def _written_read_only(response):
    """A write refused because the free period ended: 403, the words as a string, the code in its own header. Each
    check fails with what it found, so a failure says which part is wrong."""
    assert response.status_code == 403, ("a write not refused 403", response.request.url.path, response.status_code,
                                         response.text[:200])
    assert response.json() == {"detail": READ_ONLY_WORDS}, ("not the free period's words", response.text[:200])
    assert response.headers.get("x-refusal-code") == READ_ONLY_CODE, (
        "no free_period_read_only code", response.headers.get("x-refusal-code"))
    return True


def _commanded_read_only(response):
    """The same refusal through an editor command, which answers its refusals in its own shape (core/editor_commands:
    ``editor_command_rejected`` with the words as the message) and keeps the code's header."""
    assert response.status_code == 403, ("an editor command not refused 403", response.status_code,
                                         response.text[:200])
    assert response.json() == {"detail": {"code": "editor_command_rejected", "message": READ_ONLY_WORDS}}, (
        "not the free period's words in the editor's shape", response.text[:200])
    assert response.headers.get("x-refusal-code") == READ_ONLY_CODE, (
        "the editor's refusal lost the code", response.headers.get("x-refusal-code"))
    return True


def _read_only(client, headers, barn_plan=False):
    """Reads pass at both of the gate's places in core.tenancy (a router behind the facility gate; a read on a router
    mounted without it). A write is refused at each place on its own: a POST on the facility-gated router, and buying
    a trainer package, on a router behind the paid-owner gate alone (test_paywall_read_gate.WRITES); and the horses
    router's own write, which both answer. The app is told the workspace is read-only, and not that payment is
    required, so it does not send the person to the paywall."""
    for path in (PRODUCT, READ_WITHOUT_THE_FACILITY_GATE):
        read = client.get(path, headers=headers)
        assert read.status_code not in (402, 403), ("a read refused", path, read.status_code, read.text[:200])
    _written_read_only(client.post(PRODUCT, json={}, headers=headers))
    _written_read_only(client.post("/api/trainer-packages/tp_probe/purchase", json={}, headers=headers))
    _written_read_only(client.post("/api/horses", json={"name": "Hay"}, headers=headers))
    me = client.get("/api/auth/me", headers=headers).json()
    told = (me["payment_required"], me["barn_plan_required"], me.get("free_period_read_only"))
    assert told == (False, barn_plan, True), ("/auth/me: required, barn plan required, read-only", told)
    return True


def _by_editor(client, headers, user, request_id):
    source = client.get("/api/editor-sources/care_editor_barn_create", params={"subject_id": user["id"]},
                        headers=headers)
    assert source.status_code == 200, source.text
    body = {"request_id": request_id, "context": {"subject_id": user["id"], "record_id": None,
                                                  "source_version": "everyday-editor:v1"},
            "base_version": source.json()["source_version"], "data": BARN}
    return client.post("/api/editor-commands/care_editor_barn_create/create", json=body, headers=headers)


# --- a trainer on their own account ------------------------------------------------------------------------------

@pytest.mark.parametrize("tier", ["trainer_no_lesson", "trainer_lesson_15", "trainer_lesson_50"])
@pytest.mark.parametrize("offset,in_force", WHEN, ids=WHEN_IDS)
def test_a_trainer_with_a_free_period_is_let_in_until_its_end(client, isolated_app_database, monkeypatch,
                                                              tier, offset, in_force):
    clock = _pin(monkeypatch)
    _switch(monkeypatch)
    user, headers = _signup(client, role="trainer", tier=tier)
    assert _refused_on_their_own_account(client, headers)
    given = _give(client, plan_tier_code=tier, user_id=user["id"])
    assert given["barn_id"] == personal_workspace_id(user)
    clock.at = END + offset
    if in_force:
        assert _let_in_on_their_own_account(client, headers)
    else:
        assert _read_only(client, headers)
    # What they need to pay, and to leave, stays open either way.
    for path in ("/api/billing/plans", "/api/subscriptions/me", "/api/account/export"):
        assert client.get(path, headers=headers).status_code != 402, path


# --- a barn owner with no barn yet, on their own account -----------------------------------------------------------

@pytest.mark.parametrize("offset,in_force", WHEN, ids=WHEN_IDS)
def test_a_barn_owner_with_a_free_period_and_no_barn_yet_is_let_in_until_its_end(
        client, isolated_app_database, monkeypatch, offset, in_force):
    clock = _pin(monkeypatch)
    db = isolated_app_database
    _switch(monkeypatch)
    user, headers = _signup(client, role="barn_owner", tier="starter_barn")
    _give(client, plan_tier_code="advanced_barn", user_id=user["id"])
    clock.at = END + offset
    if in_force:
        assert _let_in_on_their_own_account(client, headers)
        return
    assert _read_only(client, headers)
    # Creating a barn is a write: refused at the end, by the route and by the command, with the free period's words.
    assert _written_read_only(client.post("/api/barn-access/create", json=BARN, headers=headers))
    assert _commanded_read_only(_by_editor(client, headers, user, "create-after-the-end"))
    assert db.barns.count_documents({"created_by": user["id"]}) == 0
    assert db.users.find_one({"id": user["id"]})["barn_id"] == personal_workspace_id(user)


@pytest.mark.parametrize("by", ["route", "editor"])
def test_a_barn_owner_creates_their_barn_during_a_free_period_and_it_keeps_its_end(
        client, isolated_app_database, monkeypatch, by):
    """The barn plan moves to the barn they create (core/barn_plan.py), with its end; the barn rule then reads it
    there, for the creator and for a second manager."""
    clock = _pin(monkeypatch)
    db = isolated_app_database
    _switch(monkeypatch)
    user, headers = _signup(client, role="barn_owner", tier="starter_barn")
    given = _give(client, plan_tier_code="advanced_barn", user_id=user["id"])
    clock.at = END - timedelta(days=1)
    if by == "route":
        made = client.post("/api/barn-access/create", json=BARN, headers=headers)
        assert made.status_code == 201, made.text
        barn_id = made.json()["barn"]["id"]
    else:
        made = _by_editor(client, headers, user, "create-during-the-free-period")
        assert made.status_code in (200, 201), made.text
        barn_id = db.users.find_one({"id": user["id"]})["barn_id"]
        assert barn_id != personal_workspace_id(user)
    moved = db.subscriptions.find_one({"barn_id": barn_id}, {"_id": 0})
    assert (moved["id"], moved["moved_from_row_id"], moved["plan_tier_code"]) == (
        f"comp_{barn_id}", given["id"], "advanced_barn")
    assert moved["free_period_ends_at"] == stored(END)
    assert db.barns.find_one({"id": barn_id})["subscription_id"] == moved["id"]
    # Its history follows it under the new id.
    status, read = _office(client, "GET", f"/api/admin/billing/free-periods/{moved['id']}")
    assert status == 200 and [h["action"] for h in read["history"]] == ["free_period.grant"], read
    # What is recorded under the old id after the move belongs to whatever has that id now, not to this one.
    db.billing_actions.insert_one({"id": "billing_action_after_the_move", "action": "free_period.grant",
                                   "tier": "platform", "subscription_id": given["id"],
                                   "created_at": datetime.now(timezone.utc).isoformat()})
    status, read = _office(client, "GET", f"/api/admin/billing/free-periods/{moved['id']}")
    assert status == 200 and [h["action"] for h in read["history"]] == ["free_period.grant"], read
    manager = _joins(db, barn_id, "barn_manager")
    clock.at = END - SECOND
    assert _let_in(client, headers) and _let_in(client, manager)
    clock.at = END
    assert _read_only(client, headers, barn_plan=True) and _read_only(client, manager, barn_plan=True)
    clock.at = END + SECOND
    assert _read_only(client, headers, barn_plan=True) and _read_only(client, manager, barn_plan=True)
    # Staff and members are not read by the barn rule, before or after.
    assert _let_in(client, _joins(db, barn_id, "groom"))


def test_an_earlier_comp_on_their_own_account_does_not_follow_the_free_period_to_their_barn(
        client, isolated_app_database, monkeypatch):
    """An open-ended comp on the barn owner's own account, ended, counts there as money once collected. The free
    period given on that record afterwards keeps that for their account only: when it moves to the barn they create,
    the barn has never paid once the free period's end has passed."""
    clock = _pin(monkeypatch)
    db = isolated_app_database
    _switch(monkeypatch)
    user, headers = _signup(client, role="barn_owner", tier="starter_barn")
    workspace = personal_workspace_id(user)
    db.subscriptions.insert_one({"id": f"comp_{workspace}", "barn_id": workspace, "owner_user_id": user["id"],
                                 "plan_tier_code": "advanced_barn", "status": "canceled", "billing_provider": "comped",
                                 "amount_cents": 0, "comped_at": "2026-11-01T00:00:00+00:00",
                                 "canceled_at": "2026-11-20T00:00:00+00:00"})
    given = _give(client, plan_tier_code="advanced_barn", user_id=user["id"])
    assert given["id"] == f"comp_{workspace}"
    clock.at = END - timedelta(days=1)
    made = client.post("/api/barn-access/create", json=BARN, headers=headers)
    assert made.status_code == 201, made.text
    barn_id = made.json()["barn"]["id"]
    assert db.subscriptions.find_one({"barn_id": barn_id})["moved_from_row_id"] == given["id"]
    clock.at = END - SECOND
    assert _let_in(client, headers)
    clock.at = END + SECOND
    assert _read_only(client, headers, barn_plan=True)


# --- a barn made by sign-up, the free period given to the barn ------------------------------------------------------

def _past_the_gate(response):
    """Checkout reached the step after the gate's refusals: the origin check, which this app's settings refuse (no
    frontend origin is allow-listed here), so nothing goes on to Stripe."""
    return response.status_code == 400 and response.json()["detail"] == (
        "origin_url is not in the allow-listed frontend origins.")


def _barn_that_never_paid(client, db, monkeypatch):
    """A barn owner who paid, made their barn, and whose plan then ended unpaid, through the real routes: the barn
    rule refuses its management. (test_paywall_gate_roles._created_barn and _plan_ends_unpaid, in one.)"""
    from test_paywall_gate_roles import _created_barn, _plan_ends_unpaid
    user, headers, barn_id = _created_barn(client, db, monkeypatch)
    _plan_ends_unpaid(db, barn_id)
    assert _refused(client, headers)
    return user, headers, barn_id


@pytest.mark.parametrize("offset,in_force", WHEN, ids=WHEN_IDS)
def test_a_barn_given_a_free_period_lets_its_management_in_until_its_end(
        client, isolated_app_database, monkeypatch, offset, in_force):
    clock = _pin(monkeypatch)
    db = isolated_app_database
    user, headers, barn_id = _barn_that_never_paid(client, db, monkeypatch)
    manager = _joins(db, barn_id, "barn_manager")
    given = _give(client, plan_tier_code="starter_barn", barn_id=barn_id)
    assert given["barn_id"] == barn_id
    clock.at = END + offset
    checkout = client.post("/api/subscriptions/checkout", headers=headers, json={
        "billing_cycle": "monthly", "origin_url": "http://localhost:3000", "plan_tier_code": "individual_owner"})
    if in_force:
        assert _let_in(client, headers) and _let_in(client, manager)
        assert _past_the_gate(checkout), checkout.text
    else:
        assert _read_only(client, headers, barn_plan=True) and _read_only(client, manager, barn_plan=True)
        # Which plan the barn may buy is unchanged: its own barn plan, not one of another family.
        assert checkout.status_code == 422 and checkout.json()["detail"] == gate.BARN_CHECKOUT_DETAIL, checkout.text
    # Paying for the barn's own plan is never refused by the gate.
    barn_plan = client.post("/api/subscriptions/checkout", headers=headers, json={
        "billing_cycle": "monthly", "origin_url": "http://localhost:3000", "plan_tier_code": "advanced_barn"})
    assert _past_the_gate(barn_plan), barn_plan.text


def test_a_free_period_ended_early_leaves_the_barn_read_only_at_once(client, isolated_app_database, monkeypatch):
    """Ending it clears the barn's pointer and keeps the row as the last inactive one (core/comped_plans.py): the
    free period is still the barn's last plan."""
    _pin(monkeypatch)
    db = isolated_app_database
    _, headers, barn_id = _barn_that_never_paid(client, db, monkeypatch)
    given = _give(client, plan_tier_code="starter_barn", barn_id=barn_id)
    assert _let_in(client, headers)
    status, answer = _office(client, "POST", f"/api/admin/billing/free-periods/{given['id']}/end",
                             {"reason": "The pilot finished early, back to free"})
    assert status == 200, answer
    assert db.barns.find_one({"id": barn_id})["last_inactive_subscription_id"] == given["id"]
    assert _read_only(client, headers, barn_plan=True)


def test_a_free_period_extended_after_its_end_lets_them_in_again(client, isolated_app_database, monkeypatch):
    clock = _pin(monkeypatch)
    db = isolated_app_database
    _, headers, barn_id = _barn_that_never_paid(client, db, monkeypatch)
    given = _give(client, plan_tier_code="starter_barn", barn_id=barn_id)
    clock.at = END + timedelta(days=3)
    assert _read_only(client, headers, barn_plan=True)
    status, answer = _office(client, "POST", f"/api/admin/billing/free-periods/{given['id']}/end-date",
                             {"ends_at": "2027-06-01T00:00:00Z", "reason": "Reopened for the pilot's second phase"})
    assert status == 200 and answer["change"] == "reopen", answer
    assert _let_in(client, headers)


# --- what reads the gate's answer elsewhere --------------------------------------------------------------------------

@pytest.mark.parametrize("offset,in_force", WHEN, ids=WHEN_IDS)
def test_a_limited_trials_conversion_and_the_never_paid_invite_limit_read_the_end(
        client, isolated_app_database, monkeypatch, offset, in_force):
    clock = _pin(monkeypatch)
    from core import limited_trial, outbound_invites
    from core.db import db as app_db
    _switch(monkeypatch)
    monkeypatch.setenv("OUTBOUND_INVITE_NEVER_PAID_CAP", "5")
    user, _ = _signup(client, role="trainer", tier="trainer_no_lesson")
    _give(client, plan_tier_code="trainer_no_lesson", user_id=user["id"])
    clock.at = END + offset
    workspace = personal_workspace_id(user)

    async def read():
        actor = {"id": user["id"], "role": "trainer", "barn_id": workspace}
        return await limited_trial.converted_for(app_db, user), await outbound_invites._caps(app_db, actor, workspace)

    converted, caps = client.portal.call(read)
    assert converted is in_force
    assert (caps["person"], caps["barn"]) == ((50, 100) if in_force else (5, 5))
