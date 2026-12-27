"""FF-43-R004 PR 1's worked example: support corrects an account's date of birth, and with
IDENTITY_FEATURES=audit_context the correction's intent and outcome rows say who acted, under what authority, why,
and which fields of which record changed. Every other row the same request writes shares its correlation id. The
values stay in ``metadata``, as before. With the switch off the rows are as they were.

Drives the real route behind the real request middleware, with the audit rows kept in the test's own database.
"""
from __future__ import annotations

from datetime import date

import httpx
import pytest
from fastapi import FastAPI

from core import audit
from core.middleware import RequestContextMiddleware
from routes import birthdate_corrections as routes
from test_birthdate_corrections import NOTE, PA, PATH, REASON, _seed
from test_care_editor_recovery import run_db

SUPPORT = {**PA, "platform_role": "support_admin"}
TODAY_KEYS = {"id", "ts", "barn_id", "actor_user_id", "actor_email", "actor_role", "action", "resource_type",
              "resource_id", "outcome", "status_code", "ip", "user_agent", "metadata"}
INTENT_METADATA = {"old_birthdate", "old_minor_status", "old_effective_minor_status", "new_birthdate",
                   "new_minor_status", "reason", "evidence_note", "to_adult", "action_id", "phase"}


@pytest.fixture(autouse=True)
def frozen(monkeypatch):
    from core import minor_safety, minor_sender_policy
    monkeypatch.setattr(minor_safety, "_today_utc", lambda: date(2026, 11, 9))
    monkeypatch.setattr(minor_sender_policy, "in_effect", lambda: False)
    monkeypatch.setattr("core.audit.record_denial", lambda *a, **k: None)


async def _call(db, monkeypatch, body, *, user=SUPPORT, request_id=None):
    monkeypatch.setattr(audit, "db", db)   # the route's audit rows go to this test's database
    app = FastAPI()

    async def get_user():
        return dict(user)
    app.include_router(routes.build_router(db=db, get_current_user=get_user), prefix="/api")
    transport = httpx.ASGITransport(app=RequestContextMiddleware(app))
    headers = {"X-Request-ID": request_id} if request_id else {}
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        return await client.post(PATH.format("kid-1"), json=body, headers=headers)


async def _rows(db):
    return await db.audit_log.find({}, {"_id": 0}).sort("ts", 1).to_list(None)


def _context(fields):
    return {"operator": {"user_id": "pa-1", "role": "admin", "platform_role": "support_admin"},
            "authority": {"kind": "platform_role", "ref": "support_admin"},
            "reason": {"text": REASON},
            "before": {"resource_type": "user", "id": "kid-1", "fields": fields},
            "after": {"resource_type": "user", "id": "kid-1", "fields": fields}}


def test_a_correction_to_adult_is_audited_with_its_context_and_its_requests_rows_share_one_id(monkeypatch):
    monkeypatch.setenv("IDENTITY_FEATURES", "birthdate_required,audit_context")
    # The same request writes a third row: with the minor-sender policy in effect and the guardian withholding
    # unreadable, the notice is held and a notice_held row says so (core/birthdate_corrections.tell).
    from core import birthdate_corrections as corrections, minor_sender_policy
    monkeypatch.setattr(minor_sender_policy, "in_effect", lambda: True)

    async def unreadable(*args, **kwargs):
        raise RuntimeError("synthetic withholding read failure")
    monkeypatch.setattr(corrections, "withheld_guardians", unreadable)

    async def check(db):
        await _seed(db)
        resp = await _call(db, monkeypatch, {"birthdate": "1979-08-15", "reason": REASON, "evidence_note": NOTE},
                           request_id="chosen-by-the-caller")
        assert resp.status_code == 200, resp.text
        rows = await _rows(db)
        intent = next(r for r in rows if r["action"] == "account.birthdate_corrected.intent")
        outcome = next(r for r in rows if r["action"] == "account.birthdate_corrected")
        correlation = intent["context"]["correlation_id"]
        assert len(correlation) == 32 and correlation != "chosen-by-the-caller"
        # Under 13 to adult: the date and the band change; no age basis was set, and none is.
        expected = {**_context(["birthdate", "minor_status"]), "correlation_id": correlation}
        assert intent["context"] == outcome["context"] == expected
        assert outcome["outcome"] == "success"
        assert set(intent["metadata"]) == INTENT_METADATA   # the values stay where they were
        assert (intent["metadata"]["old_birthdate"], intent["metadata"]["new_birthdate"]) == ("2019-08-15",
                                                                                            "1979-08-15")
        # Every row this request wrote carries its id; only the correction's own rows carry more.
        assert [r["action"] for r in rows if r not in (intent, outcome)] == ["account.birthdate_corrected.notice_held"]
        for row in rows:
            assert row["context"]["correlation_id"] == correlation, row["action"]
            assert "context_invalid" not in row
            if row not in (intent, outcome):
                assert row["context"] == {"correlation_id": correlation}, row["action"]
    run_db(check)


def test_a_correction_within_under_13_names_only_the_fields_that_changed(monkeypatch):
    monkeypatch.setenv("IDENTITY_FEATURES", "birthdate_required,audit_context")

    async def check(db):
        await _seed(db)
        resp = await _call(db, monkeypatch, {"birthdate": "2018-08-15", "reason": REASON})
        assert resp.status_code == 200, resp.text
        user = await db.users.find_one({"id": "kid-1"})
        assert (user["minor_status"], user["minor_status_basis"]) == ("under_13", "birthdate")
        intent = next(r for r in await _rows(db) if r["action"] == "account.birthdate_corrected.intent")
        # The band stays under 13; the date changes, and the age basis is now set from it.
        assert intent["context"]["before"]["fields"] == ["birthdate", "minor_status_basis"]
        assert intent["context"]["after"] == intent["context"]["before"]
    run_db(check)


def test_with_the_switch_off_the_correction_writes_the_rows_it_wrote_before(monkeypatch):
    monkeypatch.setenv("IDENTITY_FEATURES", "birthdate_required")

    async def check(db):
        await _seed(db)
        resp = await _call(db, monkeypatch, {"birthdate": "1979-08-15", "reason": REASON, "evidence_note": NOTE})
        assert resp.status_code == 200, resp.text
        rows = await _rows(db)
        assert {"account.birthdate_corrected.intent", "account.birthdate_corrected"} <= {r["action"] for r in rows}
        for row in rows:
            assert set(row) == TODAY_KEYS, row["action"]
        intent = next(r for r in rows if r["action"] == "account.birthdate_corrected.intent")
        assert set(intent["metadata"]) == INTENT_METADATA
    run_db(check)


def test_two_corrections_are_two_requests_with_two_ids(monkeypatch):
    monkeypatch.setenv("IDENTITY_FEATURES", "birthdate_required,audit_context")

    async def check(db):
        await _seed(db)
        for year in ("2018", "2017"):
            resp = await _call(db, monkeypatch, {"birthdate": f"{year}-08-15", "reason": REASON},
                               request_id="same-every-time")
            assert resp.status_code == 200, resp.text
        intents = [r for r in await _rows(db) if r["action"] == "account.birthdate_corrected.intent"]
        ids = {r["context"]["correlation_id"] for r in intents}
        assert len(intents) == 2 and len(ids) == 2
    run_db(check)


def test_the_authority_names_the_platform_role_the_gate_checked(monkeypatch):
    """A role stored as " Support_Admin " passes the gate, which reads it trimmed and lower-cased
    (core.permissions.platform_role); the authority records the role as the gate read it. The operator is the account as
    stored."""
    monkeypatch.setenv("IDENTITY_FEATURES", "birthdate_required,audit_context")

    async def check(db):
        await _seed(db)
        resp = await _call(db, monkeypatch, {"birthdate": "2018-08-15", "reason": REASON},
                           user={**SUPPORT, "platform_role": " Support_Admin "})
        assert resp.status_code == 200, resp.text
        intent = next(r for r in await _rows(db) if r["action"] == "account.birthdate_corrected.intent")
        assert intent["context"]["authority"] == {"kind": "platform_role", "ref": "support_admin"}
        assert intent["context"]["operator"]["platform_role"] == " Support_Admin "
    run_db(check)
