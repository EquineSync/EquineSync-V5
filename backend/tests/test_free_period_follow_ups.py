"""Free period follow-ups (PR A, switched off): what slice 1b (#2036) carried into the next slice.

The lead, on #2036's landing: all of these must be on ``main`` before ``FINANCE_FEATURES=free_period`` is switched on
anywhere.
- An official save that a late recheck let through when the free period ended mid-request (CodeRabbit on #2036).
- ``/auth/me`` dropping ``free_period_read_only`` when the barn-plan read failed (the fourth independent review).
- The admin's list and one free period's read disagreeing about the payment gate's coverage (that review's Nit).
- An answer the facility gate kept for an earlier request read while the switch is off (that review's Nit).

The banner that stayed after paying is frontend/src/components/PaymentGate.test.jsx's; the calendar status with the
switch on is tests/test_google_calendar_sync.py's.
"""
from __future__ import annotations

import asyncio
from datetime import timedelta

import pytest
from fastapi import HTTPException

from core import comped_plans
from core import paywall_gate as gate
from test_free_period_gate_paths import END, READ_ONLY_CODE, READ_ONLY_WORDS, SECOND, _give, _office, _pin, stored
from test_free_period_read_only import NOT_COVERED, _lapsed_trainer
from test_paywall_gate import _signup
from test_paywall_gate_roles import _switch

OFFICIAL_SAVE = "inventory_supply"   # an official-save lane (routes/ai_assistant.AI_OFFICIAL_SAVE_LANE_ROLES)


def _recheck(client, db, user_id, lane):
    """core.ai_workflows.current_actor, as an AI workflow calls it inside a request the gate has already admitted:
    the facility gate again, directly, with no request. ``lane`` names an official save."""
    from core import ai_workflows
    from core.db import db as app_db
    stored_user = db.users.find_one({"id": user_id}, {"_id": 0, "password_hash": 0})

    async def recheck():
        return await ai_workflows.current_actor(app_db, stored_user, lane=lane)

    return client.portal.call(recheck)


# --- an official save rechecked after the free period ended mid-request -----------------------------------------------

def test_an_official_saves_late_recheck_is_refused_once_the_free_period_has_ended(
        client, isolated_app_database, monkeypatch):
    """The confirmation was admitted while the plan was in force; the free period ends before the save's own recheck.
    A direct call has no method for the gate to judge, so it lets a read-only workspace through, as it lets reads and
    cleanup through. An official save is a write: it is refused with the free period's 403, as the gate refuses a
    write it can see. Before slice 1b that recheck answered 402."""
    user, _, clock = _lapsed_trainer(client, monkeypatch)
    assert _recheck(client, isolated_app_database, user["id"], None)["id"] == user["id"]   # a read: let through
    with pytest.raises(HTTPException) as refused:
        _recheck(client, isolated_app_database, user["id"], OFFICIAL_SAVE)
    assert (refused.value.status_code, refused.value.detail) == (403, READ_ONLY_WORDS), refused.value.detail
    assert (refused.value.headers or {}).get(gate.REFUSAL_CODE_HEADER) == READ_ONLY_CODE, refused.value.headers
    clock.at = END - SECOND
    assert _recheck(client, isolated_app_database, user["id"], OFFICIAL_SAVE)["id"] == user["id"]   # in force


def test_with_the_switch_off_the_late_recheck_refuses_as_today(client, isolated_app_database, monkeypatch):
    user, _, _ = _lapsed_trainer(client, monkeypatch)
    monkeypatch.delenv("FINANCE_FEATURES")
    for lane in (None, OFFICIAL_SAVE):
        with pytest.raises(HTTPException) as refused:
            _recheck(client, isolated_app_database, user["id"], lane)
        assert (refused.value.status_code, refused.value.detail) == (gate.STATUS_CODE, gate.DETAIL), (
            lane, refused.value.status_code, refused.value.detail)


# --- /auth/me keeps the flag when the barn-plan read fails ------------------------------------------------------------

def test_auth_me_keeps_the_read_only_flag_when_the_barn_plan_read_fails(client, isolated_app_database, monkeypatch):
    """The fourth review: the barn-plan read runs for a read-only account too (slice 1b), so a failure there must not
    take the flag with it: without it the app shows no banner and each save meets an unexplained 403."""
    _, headers, _ = _lapsed_trainer(client, monkeypatch)

    async def fails(db, user):
        raise RuntimeError("the barn-plan read failed")

    monkeypatch.setattr(gate, "barn_payment_required", fails)
    me = client.get("/api/auth/me", headers=headers)
    assert me.status_code == 200, me.text
    told = (me.json()["payment_required"], me.json()["barn_plan_required"], me.json().get("free_period_read_only"))
    assert told == (False, False, True), ("/auth/me: required, barn plan required, read-only", told)


# --- the admin's list and one free period's read agree on coverage --------------------------------------------------

def _coverage(answer):
    return answer["payment_gate_covers"], answer["payment_gate_note"]


def _listed_and_read(client):
    status, page = _office(client, "GET", "/api/admin/billing/free-periods?limit=200")
    assert status == 200, page
    found = {}
    for item in page["items"]:
        status, one = _office(client, "GET", f"/api/admin/billing/free-periods/{item['id']}")
        assert status == 200, one
        found[item["id"]] = (_coverage(item), _coverage(one["free_period"]))
    return found


def test_the_list_and_one_free_period_agree_for_two_holders_on_one_workspace(
        client, isolated_app_database, monkeypatch):
    """The list read coverage by workspace and counted it covered when any of its rows was; one free period's read
    judges the row by its own holder. Each row now gets its own holder's answer in both."""
    from core.billing_workspace import personal_workspace_id
    _pin(monkeypatch)
    _switch(monkeypatch)
    user, _ = _signup(client, role="trainer", tier="trainer_no_lesson")
    given = _give(client, plan_tier_code="trainer_no_lesson", user_id=user["id"])
    isolated_app_database.subscriptions.insert_one({
        "id": "fp_another_holder", "billing_provider": comped_plans.PROVIDER, "barn_id": personal_workspace_id(user),
        "owner_user_id": "someone-else", "plan_tier_code": "trainer_no_lesson", "status": "canceled",
        "free_period_ends_at": stored(END - timedelta(days=1))})
    found = _listed_and_read(client)
    assert found[given["id"]] == ((True, None), (True, None)), found
    assert found["fp_another_holder"] == ((False, NOT_COVERED), (False, NOT_COVERED)), found


def test_the_list_and_one_free_period_agree_on_a_row_without_a_workspace(client, isolated_app_database, monkeypatch):
    """A row that names no workspace is no workspace's plan, so its end changes nothing: one free period's read says
    so, and the list said "unknown". Both say not covered."""
    _pin(monkeypatch)
    isolated_app_database.subscriptions.insert_one({
        "id": "fp_no_workspace", "billing_provider": comped_plans.PROVIDER, "barn_id": None, "owner_user_id": None,
        "plan_tier_code": "starter_barn", "status": "active", "free_period_ends_at": stored(END)})
    assert _listed_and_read(client)["fp_no_workspace"] == ((False, NOT_COVERED), (False, NOT_COVERED))


def test_a_row_whose_holder_is_damaged_does_not_break_the_list(client, isolated_app_database, monkeypatch):
    """The independent review of this change: coverage is keyed by (workspace, holder), and a holder that is not a
    string (a row changed outside the routes) cannot be a key, so the whole list answered 500. A part that is not a
    string reads as no holder, in the list and in the one free period's read alike."""
    _pin(monkeypatch)
    isolated_app_database.subscriptions.insert_one({
        "id": "fp_damaged_holder", "billing_provider": comped_plans.PROVIDER, "barn_id": "b-damaged-holder",
        "owner_user_id": {"not": "a holder"}, "plan_tier_code": "starter_barn", "status": "active",
        "free_period_ends_at": stored(END)})
    assert _listed_and_read(client)["fp_damaged_holder"] == ((False, NOT_COVERED), (False, NOT_COVERED))


# --- an answer kept for an earlier request is never read with the switch off ----------------------------------------

def test_with_the_switch_off_an_answer_kept_from_an_earlier_request_is_never_read(monkeypatch):
    """The fourth review: a request the gate has not judged yet (the calendar status asks its read-only check before
    the gate while the switch is off) must not reuse what the gate kept for an earlier request in the same task, as an
    in-process transport runs them. With the switch off nothing of the free period's is read."""
    from core import tenancy
    monkeypatch.delenv("FINANCE_FEATURES", raising=False)
    user = {"id": "trainer-kept", "barn_id": "ws_trainer-kept", "role": "trainer"}

    class NoReads:
        def __getattr__(self, name):
            raise AssertionError(f"read {name} with the switch off")

    async def a_later_request():
        tenancy._GATE_REFUSAL.set((user["id"], user["barn_id"], gate.FREE_PERIOD_READ_ONLY))   # kept earlier
        return await tenancy.read_only_refusal(NoReads(), user)

    assert asyncio.run(a_later_request()) is None
