"""Regression test for the notification-dispatcher crash-survival fix.

Before this fix, `notifications.start_dispatcher` called `await
ensure_indexes(db)` *before* entering its `while True:` loop, and outside
that loop's own `try/except` (which only ever wrapped `drain_once`). An
exception from `ensure_indexes` -- a transient Mongo blip at boot, or an
index-option conflict -- therefore propagated straight out of the
coroutine, permanently killing the `asyncio.create_task(...)` in
`core/lifespan.py` with nothing observing the result. The only trace was
an "Task exception was never retrieved" warning; notifications silently
stopped forever, with no restart and no alert.

This test proves the fix: `ensure_indexes` failing must not stop
`start_dispatcher` from reaching its poll loop and calling `drain_once`.

No live Mongo needed -- `ensure_indexes` and `drain_once` are monkeypatched
at the module level, matching the existing fake/monkeypatch style used in
test_audit_service.py rather than the DB-fixture style used by tests that
exercise real query behavior.
"""
from __future__ import annotations

import asyncio

import pytest

import notifications


def test_start_dispatcher_survives_ensure_indexes_failure_and_enters_loop(monkeypatch):
    async def _boom(db):
        raise RuntimeError("simulated index-creation failure")

    entered_loop = []

    async def _fake_drain_once(db, mailer):
        entered_loop.append(True)
        # CancelledError is a BaseException (not Exception), so it passes
        # straight through start_dispatcher's `except Exception:` around
        # drain_once and back out of the coroutine -- a clean way to stop
        # the otherwise-infinite `while True:` loop the instant we've
        # proven it was reached, without needing real task cancellation.
        raise asyncio.CancelledError()

    async def _instant_sleep(_seconds):
        return None

    monkeypatch.setattr(notifications, "ensure_indexes", _boom)
    monkeypatch.setattr(notifications, "drain_once", _fake_drain_once)
    # Skip the real 8s post-startup settle delay and the poll-interval
    # sleep so this test runs instantly. Safe here: start_dispatcher is
    # run to completion synchronously via asyncio.run with nothing else
    # scheduled concurrently, so there is no other in-flight asyncio.sleep
    # this could interfere with.
    monkeypatch.setattr(asyncio, "sleep", _instant_sleep)

    with pytest.raises(asyncio.CancelledError):
        asyncio.run(notifications.start_dispatcher(db=object(), mailer=None))

    assert entered_loop, (
        "drain_once was never reached: the ensure_indexes failure killed "
        "start_dispatcher before it entered its poll loop"
    )


def test_start_dispatcher_logs_and_continues_when_ensure_indexes_fails(monkeypatch, caplog):
    """The failure must be logged, not swallowed silently."""
    async def _boom(db):
        raise RuntimeError("simulated index-creation failure")

    async def _fake_drain_once(db, mailer):
        raise asyncio.CancelledError()

    async def _instant_sleep(_seconds):
        return None

    monkeypatch.setattr(notifications, "ensure_indexes", _boom)
    monkeypatch.setattr(notifications, "drain_once", _fake_drain_once)
    monkeypatch.setattr(asyncio, "sleep", _instant_sleep)

    with caplog.at_level("ERROR", logger="notifications"):
        with pytest.raises(asyncio.CancelledError):
            asyncio.run(notifications.start_dispatcher(db=object(), mailer=None))

    assert any(
        "Could not create notification indexes" in rec.message
        for rec in caplog.records
    ), "the ensure_indexes failure should be logged, not swallowed silently"
