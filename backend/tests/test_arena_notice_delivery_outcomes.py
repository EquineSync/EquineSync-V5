"""Focused writer outcomes, with no database or provider connection."""
import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from pymongo.errors import AutoReconnect, DuplicateKeyError, WriteError

from core import arena_request_notices as notices, in_app_notices, minor_sender_policy


@pytest.mark.parametrize(("write_result", "error", "expected"), [
    (SimpleNamespace(), None, "delivered"),
    (SimpleNamespace(held=True), None, "not_sent"),
    (SimpleNamespace(guardian_only=True), None, "guardian_only"),
    (None, WriteError("rejected"), "failed"),
    (None, AutoReconnect("reply lost"), "unknown"),
    (None, DuplicateKeyError("unrelated unique index"), "unknown"),
])
def test_notice_result_obeys_the_inbox_writer(write_result, error, expected):
    row = {"id": "arena", "barn_id": "barn", "requested_by": "owner", "status": "declined", "type": "arena_use"}
    db = SimpleNamespace(notifications=SimpleNamespace(find_one=AsyncMock(return_value=None)))
    with (patch.object(notices.facility_features, "enabled", return_value=True),
          patch.object(notices, "eligible_requester", AsyncMock(return_value={"id": "owner"})),
          patch.object(minor_sender_policy, "in_effect", return_value=False),
          patch.object(in_app_notices, "insert_one", AsyncMock(return_value=write_result, side_effect=error))):
        assert asyncio.run(notices.notify_decision(db, row, "declined")) == expected


def test_failed_attempt_keeps_the_decision_and_original_operation():
    operation = {"actor_id": "manager", "adapter": "service_decision_notice",
                 "request_id": "operation-1", "action": "approve"}
    row = {"id": "req", "barn_id": "barn", "status": "approved", "type": "arena_use",
           "requested_by": "owner", "recovery_decision": operation}
    update = AsyncMock(return_value=SimpleNamespace(matched_count=1))
    db = SimpleNamespace(service_requests=SimpleNamespace(update_one=update))
    with (patch.object(notices.facility_features, "enabled", return_value=True),
          patch.object(notices, "notify_decision", AsyncMock(return_value="failed"))):
        result = asyncio.run(notices.finish_decision(db, row, "approved"))
    assert result["status"] == "approved" and result["notice_status"] == "failed"
    query, change = update.await_args.args
    assert query == {key: value for key, value in row.items() if key != "type"}
    assert change == {"$set": {"arena_notice_receipt": {"status": "failed", "recipient": "owner",
                                                         "operation": operation, "retried": False}}}


def test_with_notices_off_a_decision_gets_no_receipt_and_no_notice():
    row = {"id": "req", "barn_id": "barn", "status": "approved", "type": "arena_use", "requested_by": "owner",
           "recovery_decision": {"actor_id": "manager", "request_id": "operation-1"}}
    update = AsyncMock()
    db = SimpleNamespace(service_requests=SimpleNamespace(update_one=update))
    with (patch.object(notices.facility_features, "enabled", return_value=False),
          patch.object(notices, "notify_decision", AsyncMock(return_value="failed")) as notify):
        assert asyncio.run(notices.finish_decision(db, row, "approved")) is row
    notify.assert_not_awaited()
    update.assert_not_awaited()
