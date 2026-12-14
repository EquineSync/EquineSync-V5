import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from pymongo.errors import AutoReconnect

from core import acknowledgement_receipts as ack


# The repo runs no async test plugin (backend/requirements-dev.txt pins pytest alone), so the scenario runs with
# asyncio.run, as the repo's other tests do; its assertions are as written.
def test_retell_reports_when_notice_succeeded_but_marker_write_failed(monkeypatch):
    request = {
        "id": "synthetic-offer",
        "barn_id": "synthetic-barn",
        "subject_user_id": "synthetic-adult",
        ack.FIELD: {"offered": {"version": 3, "notice": ack.NOT_TOLD}},
    }
    requests = SimpleNamespace(
        find_one=AsyncMock(return_value=request),
        update_one=AsyncMock(side_effect=AutoReconnect("marker write unavailable")),
    )
    deliver_notice = AsyncMock(return_value=True)
    monkeypatch.setattr(ack, "_cannot_answer", AsyncMock(return_value=None))
    monkeypatch.setattr(ack, "_tell", deliver_notice)

    async def scenario():
        await ack.retell(
            {"document_requests": requests},
            collection="document_requests",
            request=request,
            reader_roles=("horse_owner",),
        )

    with pytest.raises(ack.Refused) as refusal:
        asyncio.run(scenario())

    assert refusal.value.status == 503
    assert refusal.value.code == "acknowledgement_told_not_recorded"
    deliver_notice.assert_awaited_once()
    requests.update_one.assert_awaited_once()
