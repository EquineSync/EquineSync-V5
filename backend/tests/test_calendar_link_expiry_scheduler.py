"""Exercise CAL-10 through the real app startup and shutdown handlers with a stepped clock."""
import asyncio
import logging
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, call

import pytest

from core import background_jobs, training_features
from .test_dunning_test_environment import _Probe


JOB = "calendar_link_expiry"
SWITCH = "DISABLE_CALENDAR_LINK_EXPIRY"
RETENTION = "CALENDAR_LINK_RETENTION_ENABLED"
BOTH = "calendar_import, calendar_private_links"
DAY = 24 * 60 * 60
DONE = {"expired": 1, "notified": 1, "held": 0, "errors": 0}


@pytest.fixture
def anyio_backend():
    return "asyncio"


class CalendarProbe(_Probe):
    def __init__(self, monkeypatch, features=BOTH, disabled="false", retention="true"):
        monkeypatch.setenv("TRAINING_FEATURES", features)
        if retention is None:
            monkeypatch.delenv(RETENTION, raising=False)
        else:
            monkeypatch.setenv(RETENTION, retention)
        self.engine = SimpleNamespace(prepare_expiry=AsyncMock(), sweep_expired=AsyncMock(return_value=DONE))
        super().__init__("true", False, core_modules={
            "training_features": training_features,
            "calendar_link_connections": self.engine,
        })
        self.env[SWITCH] = disabled
        self.env["TRAINING_FEATURES"] = features
        if retention is not None:
            self.env[RETENTION] = retention
        self.lifecycle.asyncio.gather = asyncio.gather
        self.lifecycle.logger = logging.getLogger("calendar_scheduler_test")

    def create_task(self, coro):
        if coro.cr_code.co_name != "_calendar_link_expiry_loop" or self.tasks:
            coro.close()
            pytest.fail("Started an unrelated or duplicate worker")
        task = asyncio.create_task(coro)
        self.tasks.append(task)
        return task

    async def shutdown(self):
        try:
            for handler in self.app.router.on_shutdown:
                await asyncio.wait_for(handler(), 2)
            assert self.client_closed
            assert all(task.cancelled() for task in self.tasks)
        finally:
            for task in self.tasks:
                task.cancel()
            await asyncio.gather(*self.tasks, return_exceptions=True)


def test_registry_declares_expiry_and_its_restore_switch():
    job = next((j for j in background_jobs.JOBS if j.name == JOB), None)
    assert job is not None
    assert job.switch == SWITCH
    assert background_jobs.DATA_DELETE in job.effects and background_jobs.DATA_WRITE in job.effects
    assert background_jobs.effective_states(background_jobs.disabled_environment())[JOB] is False


def test_preflight_requires_explicit_job_shutdown_for_retained_links(capsys):
    from scripts import restore_preflight

    env = {**background_jobs.disabled_environment(), RETENTION: "true", "TRAINING_FEATURES": ""}
    assert restore_preflight.report(env) == 0
    capsys.readouterr()
    del env[SWITCH]
    assert restore_preflight.report(env) == 1
    assert JOB in capsys.readouterr().out.split("refusing:", 1)[1]


@pytest.mark.anyio
@pytest.mark.parametrize("features", [BOTH, ""])
async def test_restore_switch_starts_no_retention_worker(monkeypatch, features):
    probe = CalendarProbe(monkeypatch, features=features, disabled="true")
    await probe.startup()
    try:
        assert not probe.tasks
        probe.engine.prepare_expiry.assert_not_awaited()
        probe.engine.sweep_expired.assert_not_awaited()
    finally:
        await probe.shutdown()


@pytest.mark.anyio
@pytest.mark.parametrize(("features", "retention"), [
    ("", None), ("calendar_import", None), ("calendar_private_links", None),
    ("lessons,calendar_import_extra", None), (BOTH, None), (BOTH, "false"), (BOTH, "unrecognized"),
])
async def test_never_enabled_retention_makes_no_calendar_storage_calls(monkeypatch, features, retention):
    probe = CalendarProbe(monkeypatch, features=features, retention=retention)
    await probe.startup()
    try:
        if probe.tasks:
            assert await probe.timer.next_delay() == DAY
        probe.engine.prepare_expiry.assert_not_awaited()
        probe.engine.sweep_expired.assert_not_awaited()
        assert not {"calendar_link_connections", "calendar_link_expiry_notices"}.intersection(probe.db.collections)
        assert probe.job_failures == []
    finally:
        await probe.shutdown()


@pytest.mark.anyio
@pytest.mark.parametrize("retention", ["true", "1", " YeS "])
async def test_retention_prepares_and_sweeps_on_cold_start_with_public_imports_off(monkeypatch, retention):
    probe = CalendarProbe(monkeypatch, features="", retention=retention)
    await probe.startup()
    try:
        assert await probe.timer.next_delay() == DAY
        probe.engine.prepare_expiry.assert_awaited_once_with(probe.db)
        probe.engine.sweep_expired.assert_awaited_once_with(probe.db)
    finally:
        await probe.shutdown()


@pytest.mark.anyio
@pytest.mark.parametrize("outcome", ["held", "row_errors", "prepare_raises", "sweep_raises"])
async def test_enabled_worker_prepares_then_sweeps_and_recovers(monkeypatch, caplog, outcome):
    probe = CalendarProbe(monkeypatch)
    private_marker = "synthetic-private-calendar-path"
    order = Mock()
    order.attach_mock(probe.engine.prepare_expiry, "prepare")
    order.attach_mock(probe.engine.sweep_expired, "sweep")
    counts = dict(DONE, held=int(outcome == "held"), errors=int(outcome == "row_errors"))
    if outcome == "prepare_raises":
        probe.engine.prepare_expiry.side_effect = [RuntimeError(private_marker), None]
    probe.engine.sweep_expired.side_effect = [
        RuntimeError(private_marker) if outcome == "sweep_raises" else counts, DONE]
    await probe.startup()
    try:
        assert await probe.timer.next_delay() == DAY
        expected = [call.prepare(probe.db)]
        if outcome != "prepare_raises":
            expected.append(call.sweep(probe.db))
        assert order.mock_calls == expected
        failures = [] if outcome == "held" else [JOB]
        assert probe.job_failures == failures
        probe.timer.release_initial.set()
        assert await probe.timer.next_delay() == DAY
        if outcome == "prepare_raises":
            expected.append(call.prepare(probe.db))
        assert order.mock_calls == expected + [call.sweep(probe.db)]
        assert probe.job_failures == failures
        assert private_marker not in caplog.text
    finally:
        await probe.shutdown()


@pytest.mark.anyio
async def test_shutdown_drains_an_active_sweep_before_closing_db(monkeypatch):
    probe = CalendarProbe(monkeypatch)
    entered = asyncio.Event()
    closed_during_cleanup = []

    async def blocked_sweep(db):
        entered.set()
        try:
            await asyncio.Future()
        finally:
            await asyncio.sleep(0)
            closed_during_cleanup.append(probe.client_closed)

    probe.engine.sweep_expired.side_effect = blocked_sweep
    await probe.startup()
    try:
        await asyncio.wait_for(entered.wait(), 2)
    finally:
        await probe.shutdown()
    assert closed_during_cleanup == [False]
    assert probe.job_failures == []


@pytest.mark.anyio
async def test_public_rollback_keeps_the_next_retention_sweep(monkeypatch):
    probe = CalendarProbe(monkeypatch)
    await probe.startup()
    try:
        assert await probe.timer.next_delay() == DAY
        probe.engine.sweep_expired.assert_awaited_once_with(probe.db)
        monkeypatch.setenv("TRAINING_FEATURES", "")
        probe.env["TRAINING_FEATURES"] = ""
        probe.timer.release_initial.set()
        assert await probe.timer.next_delay() == DAY
        probe.engine.prepare_expiry.assert_awaited_once_with(probe.db)
        assert probe.engine.sweep_expired.await_args_list == [call(probe.db), call(probe.db)]
    finally:
        await probe.shutdown()
