"""FF-28-R008 PR 2: every PR 1 contact-block test again, with each check read through one transaction.

The acting lead's Cedar decision (#1817, 7 Dec 2026) has a send reread the block state inside its own transaction, so
the check takes the send's session. Here every check the PR 1 tests make opens a transaction on a client of its own and
reads through it. It must give PR 1's answer, and every command it sends must carry that transaction (its session id
and transaction number, never autocommit). So no read in the check escapes the snapshot, including the shared helpers'
reads (billing, leases, grants, roles), and the check never writes. Synthetic people only."""
from __future__ import annotations

import os

import motor.motor_asyncio
import pytest
from pymongo import monitoring
from pymongo.read_concern import ReadConcern

from core import contact_blocks
from test_ff28_r008_contact_blocks import *  # noqa: F401,F403  (PR 1's tests and fixtures, collected again here)

_READS = {"find", "aggregate", "distinct", "getMore"}
# Closing a cursor (killCursors) reads nothing.
_HOUSEKEEPING = {"commitTransaction", "abortTransaction", "endSessions", "killCursors"}


class _Seen(monitoring.CommandListener):
    def __init__(self):
        self.commands = []

    def started(self, event):
        self.commands.append((event.command_name, event.command))

    def succeeded(self, event):
        pass

    def failed(self, event):
        pass


@pytest.fixture(autouse=True)
def every_check_reads_through_one_transaction(monkeypatch):
    real = contact_blocks.blocked_among

    async def through_a_transaction(db, *, barn_id, sender_id, recipient_ids, session=None):
        if session is not None or not contact_blocks.enabled():
            return await real(db, barn_id=barn_id, sender_id=sender_id, recipient_ids=recipient_ids, session=session)
        seen = _Seen()
        client = motor.motor_asyncio.AsyncIOMotorClient(os.environ["MONGO_URL"], event_listeners=[seen])
        try:
            async with await client.start_session() as own:
                async with own.start_transaction(read_concern=ReadConcern("snapshot")):
                    answer = await real(client[db.name], barn_id=barn_id, sender_id=sender_id,
                                        recipient_ids=recipient_ids, session=own)
                lsid = own.session_id
        finally:
            client.close()
        for name, command in seen.commands:
            if name in _HOUSEKEEPING:
                continue
            assert name in _READS, f"the check sent {name}"
            assert command.get("lsid") == lsid, f"{name} on {command.get(name)} left the transaction"
            assert command.get("txnNumber") is not None and command.get("autocommit") is False, command
        return answer

    monkeypatch.setattr(contact_blocks, "blocked_among", through_a_transaction)
