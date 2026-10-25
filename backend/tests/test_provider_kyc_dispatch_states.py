"""FF-40-R007: a Provider KYC email log records what the adapter answered.

Only a send the provider accepted is "sent". A dev-mode log line, a
sandbox-refused recipient, a refusal and an unknown outcome keep their own
states, and every log names the original action it is about.
"""
from __future__ import annotations

from typing import Any, Dict, List

import pytest

from test_provider_kyc_eligibility import _DB, _account, _apply, _capture_audit, _seed_vet


@pytest.mark.parametrize("answer, recorded", [
    ({"status": "sent", "id": "re_123"}, "sent"),
    ({"status": "dev_logged", "dev": True}, "not_dispatched_no_provider"),
    ({"status": "sandbox", "dev": True}, "rejected_sandbox_recipient"),
    ({"status": "error"}, "rejected_by_provider"),
    ({"status": "unknown"}, "outcome_unknown"),
    ({}, "outcome_unknown"),
])
def test_step_up_email_log_records_the_adapter_answer_and_the_original_action(monkeypatch, answer, recorded):
    _capture_audit(monkeypatch)
    monkeypatch.setenv("PROVIDER_KYC_EXTERNAL_NOTIFICATIONS_ENABLED", "true")
    calls: List[Dict[str, Any]] = []

    async def fake_send(**kwargs):
        calls.append(kwargs)
        return answer

    monkeypatch.setattr("mailer.send", fake_send)
    db = _DB()
    _seed_vet(db, _account())
    _apply(db, _account(requirements={"currently_due": ["individual.id_number"]}))
    assert len(calls) == 1 and calls[0]["preserve_ambiguity"] is True
    (log,) = db.provider_kyc_notification_log.rows
    assert log["status"] == recorded
    assert log["action_id"].startswith("acct_1:step_up:")
    assert log.get("provider_message_id") == ("re_123" if recorded == "sent" else None)
    assert len(db.notifications.rows) == 1          # the inbox row is intent, not delivery


def test_withheld_notice_keeps_its_original_action(monkeypatch):
    _capture_audit(monkeypatch)
    db = _DB()
    _seed_vet(db, _account())
    _apply(db, _account(requirements={"currently_due": ["individual.id_number"]}))
    (log,) = db.provider_kyc_notification_log.rows
    assert log["status"] == "withheld_staged_automation" and log["action_id"].startswith("acct_1:step_up:")


def test_a_new_requirement_cycle_never_reuses_an_earlier_notice_id(monkeypatch):
    _capture_audit(monkeypatch)
    db = _DB()
    _seed_vet(db, _account())
    _apply(db, _account(requirements={"currently_due": ["individual.id_number"]}))
    _apply(db, _account())                                            # cleared
    _apply(db, _account(requirements={"currently_due": ["individual.verification.document"]}))
    first, second = (row["action_id"] for row in db.provider_kyc_notification_log.rows)
    assert first != second and first.startswith("acct_1:step_up:") and second.startswith("acct_1:step_up:")
