"""Quick Add forms post through a guard that claims a receipt before the route runs (core/quick_add_commands.py).

An error after the claim stays held, since it may follow an effect, except where the handler proves the step wrote
nothing (``refusal_writes_nothing``: a pure check, or a transaction that aborts). There the claim is released: the
answer is marked quick_add_rejected, no receipt stays pending, and the form may try again. A 503 stays held, unless the
step names it as raised by a read before any write (test_limited_trial_converted_by_plan.py). Requests
here are sent as the form sends them, with X-Editor-Request-ID. Real app and MongoDB.
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import HTTPException
from pymongo.errors import PyMongoError

from core import leasee_grants as grants
from core import schedule_fences
from core.quick_add_commands import COLLECTION, CURRENT_REQUEST, refusal_writes_nothing
from test_lesson_booking_requests import BARN, db, h, ok  # noqa: F401 (db is the shared fixture)


def _at(days):
    return (datetime.now(timezone.utc) + timedelta(days=days)).replace(hour=10, minute=0, second=0, microsecond=0).isoformat()


@pytest.fixture(autouse=True)
def _horses(db):
    db.horses.insert_many([{"id": "h1", "barn_id": BARN, "name": "Apple"}, {"id": "h2", "barn_id": BARN, "name": "Berry"}])


def _lesson(client, request_id, horse="h1"):
    return client.post("/api/lessons", headers={**h("trainer_br"), "X-Editor-Request-ID": request_id}, json={
        "rider_id": "r_a", "horse_id": horse, "start_time": _at(5), "duration_min": 45, "trainer_id": "trainer_br"})


def _training(client, request_id, horse="h1"):
    return client.post("/api/training", headers={**h("trainer_br"), "X-Editor-Request-ID": request_id}, json={
        "horse_id": horse, "trainer_id": "trainer_br", "date": _at(5)[:10]})


def _stop(db):
    db.safety_stops.insert_one({"id": "stop_h1", "barn_id": BARN, "subject_type": "horse", "subject_id": "h1", "status": "active"})


def _lease(db):
    db[grants.COLLECTION].insert_one({"id": "lease_1", "barn_id": BARN, "horse_id": "h1", "grant_type": grants.GRANT_TYPE,
                                      "status": grants.STATUS_ACTIVE, "grantee_user_id": "rider_br",
                                      "lease_terms_v2": {"rights": {"riding": {"mode": "unlimited"}, "lessons": False}}})


def _ride(db):
    db.planned_rides.insert_one({"id": "pr", "barn_id": BARN, "horse_id": "h1", "rider_user_id": "lessee_x",
                                 "start_time": _at(5), "duration_min": 60, "status": "planned"})


def _rejected(response):
    assert response.status_code == 409 and response.json()["code"] == "quick_add_rejected", response.text
    return response.json()["detail"]


@pytest.mark.parametrize("setup, code", [(_lease, "lease_lessons_not_granted"), (_ride, "horse_busy")])
def test_a_refused_lesson_is_rejected_with_its_reason_and_holds_no_receipt(client, db, setup, code):
    setup(db)
    assert _rejected(_lesson(client, "refused-lesson-01"))["code"] == code
    assert db[COLLECTION].count_documents({}) == 0 and db.lessons.count_documents({}) == 0


def test_a_safety_stop_refusing_a_lesson_or_a_session_holds_no_receipt(client, db):
    _stop(db)
    assert "Safety Stop" in str(_rejected(_lesson(client, "stopped-lesson-01")))
    assert "Safety Stop" in str(_rejected(_training(client, "stopped-session-1")))
    assert db[COLLECTION].count_documents({}) == 0


def _post(client, path, request_id, body, user="manager_br"):
    return client.post(path, headers={**h(user), "X-Editor-Request-ID": request_id}, json=body)


@pytest.mark.parametrize("kind, path, body", [
    ("medication_error", "/api/incidents", {"type": "medication_error", "title": "Wrong dose", "description": "Given twice",
                                            "occurred_at": "2026-11-01T10:00:00+00:00", "medication_error": {}}),
    ("loose_horse", "/api/incidents", {"type": "loose_horse", "title": "Out", "description": "Gate open",
                                       "occurred_at": "2026-11-01T10:00:00+00:00", "loose_horse": {"containment": "unknown"}}),
    ("rider_age", "/api/riders", {"full_name": "No Age"}),
])
def test_another_quick_add_kinds_refusal_holds_no_receipt_either(client, db, kind, path, body):
    response = _post(client, path, f"other-kind-{kind}", body)
    assert response.status_code == 422 and response.json()["code"] == "quick_add_rejected", response.text
    assert db[COLLECTION].count_documents({}) == 0


def test_the_form_can_try_again_after_a_refusal(client, db):
    _lease(db)
    _rejected(_lesson(client, "try-again-000001"))
    done = ok(_lesson(client, "try-again-000002", horse="h2"))           # another horse, a new attempt
    assert done["horse_id"] == "h2"
    assert db[COLLECTION].find_one({"request_id": "try-again-000002"})["state"] == "completed"
    _rejected(_lesson(client, "try-again-000001"))                       # the refused reference answers again, not "pending"


def test_a_successful_lesson_keeps_its_receipt_and_a_retry_answers_it(client, db):
    first = ok(_lesson(client, "kept-receipt-0001"))
    assert db[COLLECTION].find_one({"request_id": "kept-receipt-0001"})["state"] == "completed"
    assert ok(_lesson(client, "kept-receipt-0001"))["id"] == first["id"] and db.lessons.count_documents({}) == 1


@pytest.mark.parametrize("send", [_lesson, _training])
def test_an_outcome_not_known_stays_held(client, db, monkeypatch, send):
    async def lost(*args, **kwargs):
        raise PyMongoError("connection lost mid-transaction")
    monkeypatch.setattr(schedule_fences, "bump_subject_fences", lost)
    response = send(client, "unknown-outcome-1")
    assert response.status_code == 503 and response.json().get("code") != "quick_add_rejected", response.text
    assert db[COLLECTION].find_one({"request_id": "unknown-outcome-1"})["state"] == "pending"


def test_a_trial_owners_horse_cap_holds_no_receipt(client, db, monkeypatch):
    async def at_the_cap(*args, **kwargs):
        raise HTTPException(409, {"code": "limited_trial_horse_cap", "message": "The limited trial covers 1 horse."})
    monkeypatch.setattr("core.limited_trial.require_horse_capacity", at_the_cap)
    assert _rejected(_post(client, "/api/horses", "trial-horse-cap-01", {"name": "Second"}))["code"] == "limited_trial_horse_cap"
    assert db[COLLECTION].count_documents({}) == 0


def test_a_refusal_outside_a_proven_step_stays_held(client, db):
    """Only a step a handler has opted in is released: this owner check has not been, so the attempt stays held."""
    response = _post(client, "/api/horses", "held-horse-owner1", {"name": "No owner"})
    assert response.status_code == 422 and response.json().get("code") != "quick_add_rejected", response.text
    assert db[COLLECTION].find_one({"request_id": "held-horse-owner1"})["state"] == "pending"


def test_a_refusal_once_the_records_insert_began_stays_held():
    """Nothing in a proven step refuses after its insert today; if it did, the receipt must stay for reconciliation."""
    receipts = MagicMock(delete_one=AsyncMock())
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(quick_add_db={COLLECTION: receipts})),
                              scope={"quick_add_key": {"_id": "k"}, "quick_add_claimed": True, "quick_add_insert_started": True})

    async def refuse():
        async with refusal_writes_nothing():
            raise HTTPException(409, "no")
    token = CURRENT_REQUEST.set(request)
    try:
        with pytest.raises(HTTPException):
            asyncio.run(refuse())
    finally:
        CURRENT_REQUEST.reset(token)
    receipts.delete_one.assert_not_awaited()
    assert request.scope["quick_add_claimed"] is True and request.scope["quick_add_key"] == {"_id": "k"}
