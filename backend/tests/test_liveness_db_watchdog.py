"""FF-44-R006: /api/health/live fails once the database has been stuck long
enough for the platform to restart the instance (core/db_watchdog.py).

The 28 Oct 2026 shape: the process answers, every database call times out,
and nothing restarts it. Dormant unless ENABLE_LIVENESS_DB_WATCHDOG is on.
"""
import ast
import asyncio
import logging
import time
from pathlib import Path

import pytest

from core import db_watchdog

ROOT = Path(__file__).resolve().parents[2]
T = db_watchdog.DEFAULT_THRESHOLD


@pytest.fixture(autouse=True)
def _disarmed():
    db_watchdog.disarm()
    yield
    db_watchdog.disarm()


# ── switch and threshold ─────────────────────────────────────────────────

def test_lifespan_starts_it_only_when_switched_on_and_pings_the_real_database():
    lifespan = (ROOT / "backend/core/lifespan.py").read_text(encoding="utf-8")
    assert ('if os.environ.get("ENABLE_LIVENESS_DB_WATCHDOG", "false").lower() in ("1", "true", "yes"):\n'
            '            asyncio.create_task(_liveness_db_watchdog_loop())') in lifespan
    assert "watchdog = db_watchdog.arm(db_watchdog.threshold())" in lifespan
    assert 'await db_watchdog.watch(watchdog, lambda: db.command("ping"))' in lifespan


@pytest.mark.parametrize("raw,expected", [
    (None, 300), ("", 300), ("abc", 300), ("600", 600), ("60", 120), ("-5", 120), (" 180 ", 180),
])
def test_threshold(raw, expected):
    env = {} if raw is None else {"LIVENESS_DB_STUCK_SECONDS": raw}
    assert db_watchdog.threshold(env) == expected


# ── the decision ─────────────────────────────────────────────────────────

def test_continuous_failure_trips_at_the_threshold():
    w = db_watchdog.Watchdog(T)
    w.record(False, 1000.0)
    w.record(False, 1000.0 + T - 1)
    assert not w.stuck(1000.0 + T - 1)
    assert w.stuck(1000.0 + T)


def test_a_success_resets_the_clock():
    w = db_watchdog.Watchdog(T)
    w.record(False, 0.0)
    w.record(True, T - 1)
    w.record(False, T)
    assert not w.stuck(2 * T - 1)           # measured from the new first failure
    assert w.stuck(2 * T)


def test_blips_never_trip():
    w = db_watchdog.Watchdog(T)
    now = 0.0
    for _ in range(100):                    # fail, fail, ok, ... for far longer than the threshold
        w.record(False, now); now += 15
        w.record(False, now); now += 15
        w.record(True, now); now += 15
    assert not w.stuck(now)


def test_start_up_grace_a_new_process_answers_live_for_the_threshold():
    # The failure clock starts at the first failed ping after arming, so a
    # process that starts with the database already gone stays live for the
    # whole threshold: each platform restart counts as a healthy start.
    clock = [5000.0]
    w = db_watchdog.arm(T)
    assert db_watchdog.stuck(lambda: clock[0]) is False
    w.record(False, clock[0])
    clock[0] += T - 1
    w.record(False, clock[0])
    assert db_watchdog.stuck(lambda: clock[0]) is False
    clock[0] += 1
    assert db_watchdog.stuck(lambda: clock[0]) is True


def test_dormant_when_not_armed():
    assert db_watchdog.stuck(lambda: 10 ** 9) is False


def test_trip_and_recovery_are_logged_once(caplog):
    w = db_watchdog.arm(T)
    w.record(False, 0.0)
    with caplog.at_level(logging.WARNING, logger="core.db_watchdog"):
        assert db_watchdog.stuck(lambda: T + 5) and db_watchdog.stuck(lambda: T + 20)
        w.record(True, T + 30)
    errors = [r for r in caplog.records if r.levelno == logging.ERROR]
    assert len(errors) == 1 and "restarts this instance" in errors[0].getMessage()
    assert any("reachable again" in r.getMessage() for r in caplog.records if r.levelno == logging.WARNING)


# ── the background pinger ────────────────────────────────────────────────

class _Clock:
    """A fake monotonic clock that the fake sleep advances."""
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now

    async def sleep(self, seconds):
        self.now += seconds


def _run(coro):
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coro)
    finally:
        leftovers = [t for t in asyncio.all_tasks(loop) if not t.done()]
        for task in leftovers:
            task.cancel()
        if leftovers:
            loop.run_until_complete(asyncio.wait(leftovers))
        loop.close()


def test_watch_records_failures_and_successes():
    outcomes = iter([RuntimeError("no primary"), RuntimeError("no primary"), None])

    async def ping():
        result = next(outcomes)
        if isinstance(result, Exception):
            raise result

    w, clock, seen = db_watchdog.Watchdog(T), _Clock(), []

    async def sleep(seconds):
        seen.append(w.failing_since)
        await clock.sleep(seconds)

    _run(db_watchdog.watch(w, ping, clock=clock, sleep=sleep, rounds=3))
    assert seen == [0.0, 0.0, None]


def test_a_hung_ping_counts_as_failed_and_is_not_restarted():
    calls = []

    async def scenario():
        never = asyncio.get_running_loop().create_future()

        def ping():
            calls.append(1)
            return never

        w, clock = db_watchdog.Watchdog(T), _Clock()
        await db_watchdog.watch(w, ping, ping_timeout=0.01, stale_after=10 ** 6, clock=clock,
                                sleep=clock.sleep, rounds=4)
        never.cancel()
        return w

    w = _run(scenario())
    assert w.failing_since == 0.0
    assert calls == [1]                       # one outstanding ping, never piled up


@pytest.mark.parametrize("slowness", [1.2, 3.0, 10.0])
def test_a_late_answer_never_counts_as_success(slowness):
    # A database answering slower than the ping budget is down for this purpose,
    # whether the late answer lands during the wait, the sleep or a later round.
    timeout = 0.02

    async def ping():
        await asyncio.sleep(timeout * slowness)

    outcomes = []

    class W(db_watchdog.Watchdog):
        def record(self, ok, now, error=None):
            outcomes.append(ok)
            super().record(ok, now, error)

    async def sleep(_):
        await asyncio.sleep(timeout * 1.5)

    _run(db_watchdog.watch(W(T), ping, ping_timeout=timeout, sleep=sleep, rounds=8))
    assert outcomes == [False] * 8


def test_a_cancelled_ping_counts_as_failed_and_the_watchdog_keeps_going():
    async def scenario():
        loop = asyncio.get_running_loop()
        futures = []

        def ping():
            future = loop.create_future()
            futures.append(future)
            if len(futures) == 1:
                loop.call_soon(future.cancel)      # e.g. the driver's executor future is cancelled
            else:
                future.set_result({"ok": 1})
            return future

        w, clock = db_watchdog.Watchdog(T), _Clock()
        seen = []

        async def sleep(seconds):
            seen.append(w.failing_since)
            await clock.sleep(seconds)

        await db_watchdog.watch(w, ping, ping_timeout=1, clock=clock, sleep=sleep, rounds=2)
        return seen

    assert _run(scenario()) == [0.0, None]


def test_a_stale_ping_gets_one_successor_and_never_more():
    # A ping stuck on a half-open connection must not decide alone, but pings never pile up.
    calls = []

    async def scenario(second_answers, rounds):
        loop = asyncio.get_running_loop()

        def ping():
            calls.append(1)
            future = loop.create_future()
            if second_answers and len(calls) == 2:
                future.set_result({"ok": 1})
            return future

        w, clock = db_watchdog.Watchdog(T), _Clock()
        await db_watchdog.watch(w, ping, ping_timeout=0.01, stale_after=40, clock=clock,
                                sleep=clock.sleep, rounds=rounds)
        return w

    # Rounds at t=0, 15, 30, 45: the first ping is older than 40 s at t=45, so its successor
    # starts there and answers, resetting the failure clock.
    assert _run(scenario(second_answers=True, rounds=4)).failing_since is None and len(calls) == 2
    calls.clear()
    w = _run(scenario(second_answers=False, rounds=12))     # both hang: no third ping, ever
    assert w.failing_since == 0.0 and len(calls) == 2


def test_a_ping_that_raises_at_once_counts_as_failed():
    def ping():
        raise RuntimeError("executor shut down")

    w, clock = db_watchdog.Watchdog(T), _Clock()
    _run(db_watchdog.watch(w, ping, clock=clock, sleep=clock.sleep, rounds=2))
    assert w.failing_since == 0.0


def test_shutdown_cancelling_the_ping_and_the_task_together_stops_it():
    # uvicorn's exit cancels every task at once, the ping included.
    async def scenario():
        loop = asyncio.get_running_loop()
        holder = {}

        def ping():
            holder["future"] = loop.run_in_executor(None, time.sleep, 0.5)
            return holder["future"]

        task = asyncio.ensure_future(db_watchdog.watch(db_watchdog.Watchdog(T), ping, ping_timeout=5))
        await asyncio.sleep(0.05)
        holder["future"].cancel()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(task, 2)

    _run(scenario())


def test_cancelling_the_watchdog_task_stops_it():
    async def scenario():
        async def ping():
            await asyncio.sleep(10)

        task = asyncio.ensure_future(db_watchdog.watch(db_watchdog.Watchdog(T), ping, ping_timeout=5))
        await asyncio.sleep(0.01)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    _run(scenario())


def test_an_episode_start_is_logged_with_the_error_class_only(caplog):
    async def ping():
        raise RuntimeError("mongodb+srv://user:hunter2@host no primary")

    clock = _Clock()
    with caplog.at_level(logging.WARNING, logger="core.db_watchdog"):
        _run(db_watchdog.watch(db_watchdog.Watchdog(T), ping, clock=clock, sleep=clock.sleep, rounds=3))
    warnings = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == 1 and "RuntimeError" in warnings[0]
    assert "hunter2" not in caplog.text and "mongodb" not in caplog.text


def test_a_ping_that_fails_after_its_budget_never_leaks_its_error(caplog):
    # The 28 Oct shape: the driver's executor future fails at 30 s, long after the
    # 10 s budget, often during the sleep. Its error carries host names; it must
    # never reach the logs (asyncio's "exception was never retrieved", or Sentry).
    import gc

    async def scenario():
        loop = asyncio.get_running_loop()

        def ping():
            future = loop.create_future()
            loop.call_later(0.03, future.set_exception,
                            RuntimeError("mongodb+srv://user:hunter2@cluster0.example.net no primary"))
            return future

        await db_watchdog.watch(db_watchdog.Watchdog(T), ping, ping_timeout=0.01,
                                sleep=lambda s: asyncio.sleep(0.05), rounds=6)
        gc.collect()
        await asyncio.sleep(0)

    with caplog.at_level(logging.DEBUG):
        _run(scenario())
        gc.collect()
    assert "hunter2" not in caplog.text and "never retrieved" not in caplog.text


def test_watch_against_a_real_database(_require_mongo):
    from motor.motor_asyncio import AsyncIOMotorClient
    import os

    async def scenario():
        client = AsyncIOMotorClient(os.environ["MONGO_URL"], serverSelectionTimeoutMS=5000)
        db = client[os.environ["DB_NAME"]]
        w, clock = db_watchdog.Watchdog(T), _Clock()
        w.record(False, 0.0)                      # a failure episode in progress
        try:
            await db_watchdog.watch(w, lambda: db.command("ping"), clock=clock, sleep=clock.sleep, rounds=1)
        finally:
            client.close()
        return w

    assert _run(scenario()).failing_since is None  # the real ping succeeded and reset it


# ── /api/health/live ─────────────────────────────────────────────────────

def test_live_is_200_when_dormant(client):
    response = client.get("/api/health/live")
    assert response.status_code == 200 and response.json()["status"] == "alive"


def test_live_is_503_once_stuck_and_200_again_after_recovery(client):
    w = db_watchdog.arm(1)
    w.record(False, 0.0)                      # monotonic clock is far past 1 s
    response = client.get("/api/health/live")
    assert response.status_code == 503
    assert response.json() == {"status": "stuck", "service": "equinesync-api", "reason": "database unreachable"}
    w.record(True, 1.0)
    assert client.get("/api/health/live").status_code == 200


def test_live_never_calls_the_database_itself():
    tree = ast.parse((ROOT / "backend/routes/system.py").read_text(encoding="utf-8"))
    handler = next(node for node in ast.walk(tree)
                   if isinstance(node, ast.AsyncFunctionDef) and node.name == "health_live")
    body = [node for statement in handler.body for node in ast.walk(statement)]  # not the decorator
    assert not any(isinstance(node, (ast.Await, ast.AsyncFor, ast.AsyncWith)) for node in body)
    names = {node.id for node in body if isinstance(node, ast.Name)}
    assert "db" not in names and "client" not in names
    calls = {ast.unparse(node.func) for node in body if isinstance(node, ast.Call)}
    assert calls == {"db_watchdog.stuck", "JSONResponse"}


def test_stuck_reads_memory_only():
    # stuck() takes no database handle and is synchronous: it cannot do I/O on the event loop.
    import inspect
    assert not inspect.iscoroutinefunction(db_watchdog.stuck)
    assert list(inspect.signature(db_watchdog.stuck).parameters) == ["clock"]
