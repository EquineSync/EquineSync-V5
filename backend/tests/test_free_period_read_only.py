"""Slice 1b: a free period that ends unpaid leaves its workspace read-only, not locked.

The agreed rules (15 Dec 2026), and the lead's points for this slice:
- a free period uses up the 14-day trial: when it ends, no separate trial starts;
- when a free period ends without a paid plan, the workspace becomes read-only (data visible, no changes) until it
  pays. It is not locked;
- only for the accounts today's 402 would refuse (core/paywall_gate.py): the free-period refusal is the payment
  refusal's other form, at the same places, with the same coverage. A workspace the gate does not cover is unchanged
  when its free period ends, and the admin is told so;
- everything is behind ``FINANCE_FEATURES=free_period``. With the switch off every answer is today's, byte for byte;
- reads pass (GET, HEAD, OPTIONS), and so does what a barn read-only for nonpayment may still do
  (``ALLOWED_WHILE_READ_ONLY``: the POSTs that are reads, payments, safety and continuity writes, the drafts' saves),
  narrowed by the same handlers (``core/tenancy.read_only_refusal``); paying a bill already issued and the sharing
  editor, with its draft and the billing age confirmation's, pass as they do for an account that is locked. A write
  gets 403 with its own words, as a string, and its code in the ``X-Refusal-Code`` header, which a browser on the
  app's origin may read;
- the way out stays open: checkout is reached, and paying opens the workspace again.

The paths each check takes, and the free period given through the admin route with the clock pinned, are
tests/test_free_period_gate_paths.py's.
"""
from __future__ import annotations

import asyncio
import uuid
from datetime import timedelta

import pytest

from core import paywall_gate as gate
from test_free_period_gate_paths import (BARN, END, READ_ONLY_WORDS, SECOND, _barn_that_never_paid, _by_editor,
                                         _commanded_read_only, _give, _office, _past_the_gate, _pin, _read_only,
                                         _written_read_only)
from test_free_period_gate_paths import _no_inherited_billing_origins  # noqa: F401 (autouse: checkout's origin list)
from test_paywall_gate import PRODUCT, _paid, _signup
from test_paywall_gate_roles import READ_WITHOUT_THE_FACILITY_GATE, _joins, _let_in, _refused, _switch

NOT_COVERED = "Not covered by the payment gate: nothing changes when this free period ends."


def _lapsed_trainer(client, monkeypatch, tier="trainer_no_lesson"):
    """A self-serve trainer the gate covers, given a free period through the admin route, the clock a second past its
    end."""
    clock = _pin(monkeypatch)
    _switch(monkeypatch)
    user, headers = _signup(client, role="trainer", tier=tier)
    _give(client, plan_tier_code=tier, user_id=user["id"])
    clock.at = END + SECOND
    return user, headers, clock


# --- the switch off: today's answers, byte for byte ------------------------------------------------------------------

WRITES_AND_READS = [("GET", PRODUCT, None), ("GET", READ_WITHOUT_THE_FACILITY_GATE, None), ("POST", PRODUCT, {}),
                    ("POST", "/api/horses", {"name": "Hay"})]


def test_with_the_switch_off_a_lapsed_free_period_is_refused_exactly_as_today(
        client, isolated_app_database, monkeypatch):
    """The free period was given while the switch was on; it is then switched off. Each answer is the one an account
    that never had a free period gets today: the same status, the same bytes, no refusal code."""
    _, headers, _ = _lapsed_trainer(client, monkeypatch)
    _, never = _signup(client, role="trainer", tier="trainer_no_lesson")
    monkeypatch.delenv("FINANCE_FEATURES")
    for method, path, body in WRITES_AND_READS:
        lapsed = client.request(method, path, json=body, headers=headers)
        today = client.request(method, path, json=body, headers=never)
        assert lapsed.status_code == today.status_code == 402, (path, lapsed.text)
        assert lapsed.content == today.content and "x-refusal-code" not in lapsed.headers, path
    lapsed_me = client.get("/api/auth/me", headers=headers).json()
    assert "free_period_read_only" not in lapsed_me
    assert (lapsed_me["payment_required"], lapsed_me["barn_plan_required"]) == (True, False)


def test_with_the_switch_off_creating_a_barn_after_a_lapsed_free_period_is_refused_as_today(
        client, isolated_app_database, monkeypatch):
    clock = _pin(monkeypatch)
    _switch(monkeypatch)
    user, headers = _signup(client, role="barn_owner", tier="starter_barn")
    other, never = _signup(client, role="barn_owner", tier="starter_barn")
    _give(client, plan_tier_code="starter_barn", user_id=user["id"])
    clock.at = END + SECOND
    monkeypatch.delenv("FINANCE_FEATURES")
    lapsed = client.post("/api/barn-access/create", json=BARN, headers=headers)
    today = client.post("/api/barn-access/create", json=BARN, headers=never)
    assert lapsed.status_code == today.status_code == 402 and lapsed.content == today.content, lapsed.text
    command = _by_editor(client, headers, user, "create-with-the-switch-off")
    today = _by_editor(client, never, other, "create-with-the-switch-off")
    assert command.status_code == today.status_code == 402 and command.content == today.content, command.text
    assert "x-refusal-code" not in command.headers


# --- what a read-only workspace may still do --------------------------------------------------------------------------

def test_a_lapsed_free_period_is_read_only_not_locked_a_second_before_it_is_not(
        client, isolated_app_database, monkeypatch):
    user, headers, clock = _lapsed_trainer(client, monkeypatch)
    clock.at = END - SECOND
    wrote = client.post("/api/horses", json={"name": "Hay"}, headers=headers)
    assert wrote.status_code not in (402, 403), wrote.text
    clock.at = END + SECOND
    assert _read_only(client, headers)


def test_a_read_only_workspace_still_reads_exports_pays_its_bills_and_shares(client, isolated_app_database,
                                                                             monkeypatch):
    """What dunning's read-only barn may still do, the same here: the POSTs that are reads (ALLOWED_WHILE_READ_ONLY),
    paying a bill already issued (BILL_PAYMENT_ROUTES) and the sharing editor (SHARING_ROUTES). Each reaches its
    route, which gives its own answer; none is the free period's refusal."""
    _, headers, _ = _lapsed_trainer(client, monkeypatch)
    for method, path, body in [("POST", "/api/reports/export", {}),
                               ("POST", f"/api/invoices/{uuid.uuid4().hex}/viewed", None),
                               ("PUT", f"/api/horses/{uuid.uuid4().hex}/member-sharing", {"members": []})]:
        answer = client.request(method, path, json=body, headers=headers)
        assert answer.headers.get("x-refusal-code") is None and answer.status_code not in (402,), (path, answer.text)
        if answer.status_code == 403:
            assert answer.json().get("detail") != READ_ONLY_WORDS, path
    # The plan page's reads, and leaving with one's data, answer.
    for path in ("/api/billing/plans", "/api/subscriptions/me", "/api/account/export"):
        assert client.get(path, headers=headers).status_code not in (402, 403), path


def test_what_the_gate_lets_through_for_its_handler_to_narrow_is_narrowed_too(
        client, isolated_app_database, monkeypatch):
    """ALLOWED_WHILE_READ_ONLY lets some writes past the gate for the handler to narrow (FF-07-R007,
    core/tenancy.read_only_refusal): of a horse's stays only one physically leaving, and of private drafts only the
    transfer editor's. A free period's read-only is narrowed the same way, with its own words and code; the screens'
    own probes (a medication order's can_order, a calendar's can_connect) read it through read_only_for. Independent
    review of slice 1b: an arrival stay and any editor's draft went through."""
    from core.db import db as app_db
    from core.tenancy import read_only_for
    clock = _pin(monkeypatch)
    db = isolated_app_database
    user, headers, barn_id = _barn_that_never_paid(client, db, monkeypatch)
    _give(client, plan_tier_code="starter_barn", barn_id=barn_id)
    clock.at = END + SECOND
    monkeypatch.setenv("HLC_FEATURES", "arrivals")
    horse_id = f"h_{uuid.uuid4().hex[:8]}"
    db.horses.insert_one({"id": horse_id, "barn_id": barn_id, "name": "Hay", "owner_id": user["id"]})
    arrival = client.post("/api/horse-stays", json={"horse_id": horse_id, "kind": "arrival",
                                                    "request_id": str(uuid.uuid4())}, headers=headers)
    assert _written_read_only(arrival)
    assert db.horse_stays.count_documents({"horse_id": horse_id}) == 0
    draft = client.post("/api/recovery-drafts/open", json={"adapter": "document_editor_scan", "subject_id": barn_id,
                                                           "source_version": "everyday-editor:v1"}, headers=headers)
    assert _written_read_only(draft)
    transfer = client.post("/api/recovery-drafts/open",
                           json={"adapter": "care_editor_transfer", "subject_id": horse_id}, headers=headers)
    assert transfer.headers.get("x-refusal-code") is None and transfer.status_code != 403, transfer.text
    row = db.users.find_one({"id": user["id"]}, {"_id": 0})
    assert client.portal.call(read_only_for, app_db, row) is True


def test_the_drafts_the_gate_keeps_open_are_not_narrowed_more_than_when_locked(
        client, isolated_app_database, monkeypatch):
    """The sharing editor's and the billing age confirmation's private drafts are let past the gate for an account it
    refuses (core/tenancy._sharing_draft_call: access given can always be revoked, a bill issued can always be paid).
    In a workspace read-only after its free period, each of their calls gets the answer it gets today, with the switch
    off, when the account is locked: never the free period's refusal. Second independent review of slice 1b: the
    handler's narrowing refused them, so read-only was stricter than locked."""
    user, headers, _ = _lapsed_trainer(client, monkeypatch)
    db = isolated_app_database
    policy = client.get("/api/billing/age-eligibility", headers=headers).json().get("policy_id")
    seeded = {}
    for adapter in ("care_editor_access_sharing", "billing_age_confirmation"):
        seeded[adapter] = str(uuid.uuid4())
        db.private_input_recovery.insert_one({"draft_id": seeded[adapter], "user_id": user["id"], "adapter": adapter,
                                              "revision": 0})
    calls = [("POST", "/api/recovery-drafts/open", {"adapter": "care_editor_access_sharing", "subject_id": "h_probe",
                                                    "record_id": None, "source_version": "everyday-editor:v1"}),
             ("POST", "/api/recovery-drafts/open", {"adapter": "billing_age_confirmation", "subject_id": user["id"],
                                                    "record_id": None, "source_version": policy}),
             # A save the body check accepts, so it reaches the handler's narrowing (third independent review).
             ("PUT", f"/api/recovery-drafts/{seeded['care_editor_access_sharing']}",
              {"expected_revision": 0, "write_id": "write_probe_1", "nonce_b64": "A" * 16, "ciphertext_b64": "A" * 24}),
             ("DELETE", f"/api/recovery-drafts/{seeded['billing_age_confirmation']}?expected_revision=7", None)]
    read_only = [client.request(m, p, json=b, headers=headers) for m, p, b in calls]
    monkeypatch.delenv("FINANCE_FEATURES")
    locked = [client.request(m, p, json=b, headers=headers) for m, p, b in calls]
    for (method, path, _), on, off in zip(calls, read_only, locked):
        assert on.headers.get("x-refusal-code") is None, (method, path, on.status_code, on.text[:200])
        assert (on.status_code, on.json()) == (off.status_code, off.json()), (method, path, on.text[:200],
                                                                              off.text[:200])


def test_a_handler_reuses_the_gates_answer_in_the_same_request(client, isolated_app_database, monkeypatch):
    """The facility gate reads the refusal once for the request; a handler that narrows what it lets through (an
    arrival stay here) reuses that answer instead of reading it again (second independent review of slice 1b)."""
    from core import paywall_gate
    clock = _pin(monkeypatch)
    db = isolated_app_database
    user, headers, barn_id = _barn_that_never_paid(client, db, monkeypatch)
    _give(client, plan_tier_code="starter_barn", barn_id=barn_id)
    clock.at = END + SECOND
    monkeypatch.setenv("HLC_FEATURES", "arrivals")
    horse_id = f"h_{uuid.uuid4().hex[:8]}"
    db.horses.insert_one({"id": horse_id, "barn_id": barn_id, "name": "Hay", "owner_id": user["id"]})
    real, reads = paywall_gate.refusal, []

    async def counted(*args, **kwargs):
        reads.append(1)
        return await real(*args, **kwargs)
    monkeypatch.setattr(paywall_gate, "refusal", counted)
    arrival = client.post("/api/horse-stays", json={"horse_id": horse_id, "kind": "arrival",
                                                    "request_id": str(uuid.uuid4())}, headers=headers)
    assert _written_read_only(arrival)
    assert len(reads) == 1, reads


def _gate_and_its_answer(monkeypatch, refused_when):
    """The facility gate itself (core/tenancy), over a database with no barns, with core.paywall_gate.refusal
    answering ``refused_when(user)``: what a handler's read_only_refusal then reuses or reads (third independent
    review: the gate's answer must be the right person's, in the right barn, in this request)."""
    from core import tenancy

    class _Barns:
        async def find_one(self, *_a, **_k):
            return None

    class _Db:
        barns = _Barns()

    async def refusal(_db, user):
        return refused_when(user)
    monkeypatch.setattr(gate, "refusal", refusal)
    monkeypatch.setenv("FINANCE_FEATURES", "free_period")
    return tenancy, tenancy.make_require_active_facility(_Db(), lambda: None), _Db()


def test_the_gates_answer_for_another_barn_is_not_reused_for_this_one(monkeypatch):
    """The gate is also called directly for the same person switched into another barn (core/owner_document_contexts):
    that call's answer must not answer for the barn the handler is in."""
    tenancy, facility_gate, db = _gate_and_its_answer(
        monkeypatch, lambda user: gate.FREE_PERIOD_READ_ONLY if user.get("barn_id") == "lapsed_barn" else None)
    person = {"id": "u1", "role": "barn_manager", "barn_id": "paid_barn"}

    async def one_request():
        await facility_gate(user=person, request=None)
        await facility_gate(user={**person, "barn_id": "lapsed_barn"}, request=None)
        return await tenancy.read_only_refusal(db, person)
    assert asyncio.run(one_request()) is None


def test_the_gates_answer_is_not_carried_into_the_next_request_in_the_same_task(monkeypatch):
    """Two requests in one task (as an in-process transport runs them): the second, a platform admin in session, is let
    past before the payment gate is read, and must not reuse the first's answer."""
    from privileged_session_support import proven_verdict
    tenancy, facility_gate, db = _gate_and_its_answer(
        monkeypatch, lambda user: None if user.get("_privileged_session") else gate.FREE_PERIOD_READ_ONLY)
    person = {"id": "u1", "role": "barn_manager", "barn_id": "lapsed_barn", "platform_role": "super_admin"}
    in_session = {**person, "_privileged_session": proven_verdict()}

    async def two_requests():
        await facility_gate(user=person, request=None)        # the first: read-only, answer kept
        await facility_gate(user=in_session, request=None)    # the second: let past before the gate reads
        return await tenancy.read_only_refusal(db, in_session)
    assert asyncio.run(two_requests()) is None


@pytest.mark.parametrize("paid_once,covered", [(True, False), (False, True)], ids=["paid_once", "never_paid"])
def test_a_workspace_that_once_paid_is_not_covered_and_nothing_changes_at_the_end(
        client, isolated_app_database, monkeypatch, paid_once, covered):
    """has_paid and barn_payment_required both stop at workspace_has_paid, so a workspace money was once collected for
    (and kept) is let in after its free period ends: the admin is told nothing changes. One whose only plan row is the
    free period is covered, and is read-only after the end."""
    from core.billing_workspace import personal_workspace_id
    db = isolated_app_database
    clock = _pin(monkeypatch)
    _switch(monkeypatch)
    user, headers = _signup(client, role="trainer", tier="trainer_no_lesson")
    workspace = personal_workspace_id(user)
    if paid_once:
        db.payments.insert_one({"id": uuid.uuid4().hex, "barn_id": workspace, "status": "succeeded",
                                "amount_cents": 2900, "subscription_id": "sub_paid_once"})
    given = _give(client, plan_tier_code="trainer_no_lesson", user_id=user["id"])
    assert db.subscriptions.count_documents({"barn_id": workspace}) == 1        # the free period's row alone
    assert (given["payment_gate_covers"], given["payment_gate_note"]) == (covered, None if covered else NOT_COVERED)
    clock.at = END + SECOND
    if covered:
        assert _read_only(client, headers)
        return
    me = client.get("/api/auth/me", headers=headers).json()
    assert (me["payment_required"], me.get("free_period_read_only")) == (False, None)
    wrote = client.post("/api/horses", json={"name": "Hay"}, headers=headers)
    assert wrote.status_code not in (402, 403), wrote.text


def test_the_refusal_code_reaches_a_browser_on_the_apps_origin(client, isolated_app_database, monkeypatch):
    """The app and the API are on different origins; a browser hides a response header the API does not expose."""
    _, headers, _ = _lapsed_trainer(client, monkeypatch)
    wrote = client.post("/api/horses", json={"name": "Hay"}, headers={**headers, "Origin": "https://app.example.com"})
    assert _written_read_only(wrote), wrote.text
    exposed = {h.strip().lower() for h in wrote.headers.get("access-control-expose-headers", "").split(",")}
    assert "x-refusal-code" in exposed, wrote.headers


def test_management_of_a_barn_whose_free_period_lapsed_is_read_only_and_its_staff_are_not_read(
        client, isolated_app_database, monkeypatch):
    clock = _pin(monkeypatch)
    db = isolated_app_database
    _, headers, barn_id = _barn_that_never_paid(client, db, monkeypatch)
    manager = _joins(db, barn_id, "barn_manager")
    groom = _joins(db, barn_id, "groom")
    _give(client, plan_tier_code="starter_barn", barn_id=barn_id)
    clock.at = END + SECOND
    # The barn's management is told the barn needs its own barn plan (barn_plan_required), as it is when locked.
    assert _read_only(client, headers, barn_plan=True) and _read_only(client, manager, barn_plan=True)
    assert _let_in(client, groom)
    assert "free_period_read_only" not in client.get("/api/auth/me", headers=groom).json()
    # With the switch off, today's answers: locked, and the barn-plan note as before.
    monkeypatch.delenv("FINANCE_FEATURES")
    assert _refused(client, headers) and _refused(client, manager)


# --- the way out ------------------------------------------------------------------------------------------------------

def test_a_read_only_workspace_reaches_checkout_and_paying_opens_it_again(client, isolated_app_database, monkeypatch):
    user, headers, _ = _lapsed_trainer(client, monkeypatch)
    checkout = client.post("/api/subscriptions/checkout", headers=headers, json={
        "billing_cycle": "monthly", "origin_url": "http://localhost:3000", "plan_tier_code": "trainer_no_lesson"})
    assert _past_the_gate(checkout), checkout.text
    _paid(isolated_app_database, user, status="active", plan="trainer_no_lesson")
    wrote = client.post("/api/horses", json={"name": "Hay"}, headers=headers)
    assert wrote.status_code not in (402, 403), wrote.text
    me = client.get("/api/auth/me", headers=headers).json()
    assert (me["payment_required"], me.get("free_period_read_only")) == (False, None)


def test_a_barn_owner_whose_free_period_lapsed_creates_the_barn_once_they_pay_with_the_same_request(
        client, isolated_app_database, monkeypatch):
    """Creating a barn is a write. Refused at the end, by the route and by the editor command, with the free period's
    words and code; nothing is made and no receipt is left waiting. Once they pay, the same request goes through."""
    clock = _pin(monkeypatch)
    db = isolated_app_database
    _switch(monkeypatch)
    user, headers = _signup(client, role="barn_owner", tier="starter_barn")
    _give(client, plan_tier_code="starter_barn", user_id=user["id"])
    clock.at = END + SECOND
    assert _written_read_only(client.post("/api/barn-access/create", json=BARN, headers=headers))
    assert _commanded_read_only(_by_editor(client, headers, user, "create-once-paid"))
    assert db.barns.count_documents({"created_by": user["id"]}) == 0
    assert db.registered_editor_command_receipts.count_documents({"actor_id": user["id"], "state": "pending"}) == 0
    _paid(db, user, status="trialing", plan="starter_barn")
    again = _by_editor(client, headers, user, "create-once-paid")
    assert again.status_code in (200, 201) and again.json().get("state") != "rejected", again.text
    assert db.barns.count_documents({"created_by": user["id"]}) == 1


def test_a_free_period_that_lapses_after_the_claim_releases_the_receipt(client, isolated_app_database, monkeypatch):
    """As a plan that lapses after the claim (test_paywall_gate_roles): the route's own check after the claim refuses
    with the free period's words, which the editor takes as a witness that nothing was made. The receipt is released
    as rejected, not left pending. A receipt is the answer to its request id (core/editor_commands), so that id
    replays the rejection, as it does for today's 402; the editor's next save, a new request, goes through once they
    pay. (When the refusal comes before the claim, the usual case, no receipt is written and the same id goes
    through: test_a_barn_owner_whose_free_period_lapsed_creates_the_barn_once_they_pay_with_the_same_request.)"""
    db = isolated_app_database
    _pin(monkeypatch)
    _switch(monkeypatch)
    user, headers = _signup(client, role="barn_owner", tier="starter_barn")
    _paid(db, user, status="trialing", plan="starter_barn")
    asked = []

    async def lapsed_from_the_claim(_db, _user):
        """The gate's one reading (core/paywall_gate.refusal): let in until the receipt exists, read-only from then
        until they pay."""
        lapsed = db.registered_editor_command_receipts.count_documents({"actor_id": user["id"]}) > 0 and not paid_now
        asked.append(lapsed)
        return gate.FREE_PERIOD_READ_ONLY if lapsed else None
    paid_now = False
    monkeypatch.setattr(gate, "refusal", lapsed_from_the_claim)
    command = _by_editor(client, headers, user, "create-lapsed-after-the-claim")
    assert asked and asked[0] is False and True in asked
    told = command.json()
    assert command.status_code == 200 and (told["state"], told["rejection_code"]) == (
        "rejected", "module_action_not_applied"), told
    assert told["message"] == READ_ONLY_WORDS
    assert db.registered_editor_command_receipts.count_documents({"actor_id": user["id"], "state": "pending"}) == 0
    assert db.barns.count_documents({"created_by": user["id"]}) == 0
    paid_now = True
    replayed = _by_editor(client, headers, user, "create-lapsed-after-the-claim")
    assert replayed.status_code == 200 and replayed.json() == told, replayed.text
    again = _by_editor(client, headers, user, "create-after-paying")
    assert again.status_code in (200, 201) and again.json().get("state") != "rejected", again.text
    assert db.barns.count_documents({"created_by": user["id"]}) == 1


# --- the admin is told when nothing will change -----------------------------------------------------------------------

@pytest.mark.parametrize("named,covered", [("barn_owner,trainer", True), ("", False)])
def test_the_admin_is_told_when_the_gate_does_not_cover_the_workspace(
        client, isolated_app_database, monkeypatch, named, covered):
    """A trainer the gate covers while PAYWALL_GATE_ROLES names trainers, and the same trainer while it names no one:
    nothing changes for them when the free period ends, and the grant, the read and the list say so."""
    _pin(monkeypatch)
    user, _ = _signup(client, role="trainer", tier="trainer_no_lesson")
    monkeypatch.setenv(gate.ROLES_ENV, named)
    given = _give(client, plan_tier_code="trainer_no_lesson", user_id=user["id"])
    status, read = _office(client, "GET", f"/api/admin/billing/free-periods/{given['id']}")
    assert status == 200, read
    status, listed = _office(client, "GET", "/api/admin/billing/free-periods")
    assert status == 200, listed
    [item] = [i for i in listed["items"] if i["id"] == given["id"]]
    for view in (given, read["free_period"], item):
        assert view["payment_gate_covers"] is covered
        assert view.get("payment_gate_note") == (None if covered else NOT_COVERED)


def test_a_coverage_read_that_fails_after_a_grant_does_not_turn_the_grant_into_an_error(
        client, isolated_app_database, monkeypatch):
    """The grant is made before its answer reads the coverage; a failed read must not answer 500 for a change that was
    made (the admin's retry would then be refused as a free period that exists). The answer says it is unknown."""
    _pin(monkeypatch)
    user, _ = _signup(client, role="trainer", tier="trainer_no_lesson")

    async def unavailable(*_a, **_k):
        raise RuntimeError("coverage read failed")
    monkeypatch.setattr(gate, "workspace_covered", unavailable)
    given = _give(client, plan_tier_code="trainer_no_lesson", user_id=user["id"])
    assert (given["payment_gate_covers"], given["payment_gate_note"]) == (None, None)


# --- a free period uses up the trial ----------------------------------------------------------------------------------

def test_a_free_period_uses_up_the_trial(monkeypatch):
    """The agreed rule: when a free period ends, no separate trial starts. Checkout counts the plans an account has
    had (routes/subscriptions.plans_ever_had), and the free period is one: the next plan is bought with no trial."""
    import httpx
    from fastapi import FastAPI
    from privileged_session_support import proven_verdict
    from routes.admin_billing_actions import build_router
    from test_barn_plan_follows_new_barn import _scenario, _signed_up
    from test_free_period_gate_paths import Clock, NOW, stored
    from test_one_trial_per_account import _press, _trial
    import core.free_periods as fp

    monkeypatch.setenv("FINANCE_FEATURES", "free_period")
    clock = Clock(NOW)
    monkeypatch.setattr(fp, "now", clock)
    admin = {"id": "free-period-trial-administrator", "role": "admin", "barn_id": "hq",
             "platform_role": "super_admin", "_privileged_session": proven_verdict()}

    from core import audit

    async def check(w):
        monkeypatch.setattr(audit, "db", w.db)      # the grant's audit record, in the harness's own database

        async def current():
            return dict(admin)
        office = FastAPI()
        office.include_router(build_router(db=w.db, get_current_user=current), prefix="/api")
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=office), base_url="http://office") as api:
            given = await api.post("/api/admin/billing/free-periods", json={
                "plan_tier_code": "trainer_lesson_15", "user_id": w.person["id"], "ends_at": stored(END),
                "reason": "Pilot trainer, free through the spring"})
            assert given.status_code == 200, given.text
        clock.at = END + timedelta(days=1)
        bought = await _press(w, "trainer_lesson_15")
        assert bought.status_code == 200, bought.text
        assert bought.json()["trial_days"] is None and _trial(w.stripe.sessions[-1]) is None
    trainer = _signed_up(uid=f"u_fp_{uuid.uuid4().hex[:6]}", role="trainer", plan="trainer_lesson_15")
    _scenario(check, monkeypatch, person=trainer)
