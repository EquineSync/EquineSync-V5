"""Closing a receipt: two lines another read or an earlier return would cover for (issue 1953).

* an action whose plan could not be saved has a claim and no intent row: closing it answers no intent;
* a check that gives way to a command which landed meanwhile completes the receipt in the same pass, so it
  also reads whether the outcome was recorded. A later pass alone would leave that unknown.
"""
from __future__ import annotations

import asyncio

import httpx

from core import admin_action_claims as claims
from core.editor_commands import COLLECTION as RECEIPTS
from test_admin_receipt_closing_g4b import _age, _claim, _closed, _failing, _receipt, _send
from test_admin_support_runner_g4 import COMMAND, NOTE, _audit, _claims, _envelope, _key, _value, desk
from test_admin_webhook_note_runner_g2 import _entered, _Hold, _install

__all__ = ["desk"]


def test_an_action_that_stopped_before_its_intent_gets_no_audit_row(desk, monkeypatch):  # noqa: F811
    envelope = _envelope(desk, "status", {"status": "waiting"}, _key("plan"))
    state = _failing(monkeypatch, claims.COLLECTION, "update_one", lambda q, u, *a: "plan" in (u.get("$set") or {}))
    _closed(desk, envelope, _send(desk, "status", envelope), claims.REFUSED_REASON)
    claim = _claim(desk, envelope)
    assert state["armed"] is False and claim["plan"] is None
    assert desk.db.audit_log.count_documents({"metadata.action_id": claim["action_id"]}) == 0


def test_a_check_that_gave_way_to_a_landed_command_says_its_outcome_was_recorded(desk, monkeypatch):  # noqa: F811
    """The check is held at its seal. The command lands and records its outcome, and is held before it saves its receipt."""
    envelope = _envelope(desk, "notes", {"body": NOTE}, _key("second-look"))

    async def run():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=desk.client.app),
                                     base_url="http://testserver") as api:
            original = _Hold(claims.COLLECTION, "insert_one", lambda doc, *a: doc.get("state") == claims.RUNNING)
            sealed = _Hold(claims.COLLECTION, "insert_one", lambda doc, *a: doc.get("state") == claims.SEALED)
            saving = _Hold(RECEIPTS, "update_one", lambda q, u, *a: (u.get("$set") or {}).get("state") == "completed")
            _install(monkeypatch, [original, sealed, saving])
            command = asyncio.ensure_future(api.post(COMMAND + "notes", headers=desk.headers, json=envelope))
            await _entered(original, command)
            _age(desk, envelope)
            check = asyncio.ensure_future(api.get(f"{COMMAND}notes/{envelope['request_id']}", headers=desk.headers))
            await _entered(sealed, check)
            original.go.set()
            await _entered(saving, command)
            before = _receipt(desk, envelope)["state"]
            sealed.go.set()
            checked = await check
            saving.go.set()
            return before, checked, await command

    before, checked, command = desk.client.portal.call(run)
    assert before == "pending"
    assert checked.status_code == 200 and checked.json()["state"] == "completed", checked.text
    assert checked.json()["result"]["audit_outcome_recorded"] is True, checked.text
    assert command.status_code == 200 and command.json()["state"] == "completed", command.text
    action_id = _claim(desk, envelope)["action_id"]
    assert checked.json()["result"]["audit_action_id"] == action_id and len(_audit(desk, action_id, "outcome")) == 1
    assert _value(desk, "notes") == [{"body": NOTE}] and [c["state"] for c in _claims(desk)] == [claims.COMPLETED]
