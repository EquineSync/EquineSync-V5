"""FF-44-R006: /api/health/live fails once the database has been stuck long
enough for the platform to restart the instance (core/db_watchdog.py).

The 28 Oct 2026 shape: the process answers, every database call times out,
and nothing restarts it. Dormant unless ENABLE_LIVENESS_DB_WATCHDOG is on.
"""
import ast
import asyncio
import logging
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

def test_off_unless_switched_on():
    assert db_watchdog.enabled({}) is False
    assert db_watchdog.enabled({"ENABLE_LIVENESS_DB_WATCHDOG": "false"}) is False
    assert db_watchdog.enabled({"ENABLE_LIVENESS_DB_WATCHDOG": "true"}) is True


@pytest.mark.parametrize("raw,expected", [
    (None, 300), ("", 300), ("abc", 300), ("600", 600), ("30", 60), ("-5", 60), (" 120 ", 120),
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

def _run(coro):
    return asyncio.new_event_loop().run_until_complete(coro)


def test_watch_records_failures_and_successes():
    outcomes = iter([RuntimeError("no primary"), RuntimeError("no primary"), None])
    clock = iter([0.0, 15.0, 30.0])

    async def ping():
        result = next(outcomes)
        if isinstance(result, Exception):
            raise result

    w = db_watchdog.Watchdog(T)
    seen = []

    async def sleep(_):
        seen.append(w.failing_since)

    _run(db_watchdog.watch(w, ping, clock=lambda: next(clock), sleep=sleep, rounds=3))
    assert seen == [0.0, 0.0, None]


def test_a_hung_ping_counts_as_failed_and_is_not_restarted():
    calls = []

    async def scenario():
        never = asyncio.get_running_loop().create_future()

        def ping():
            calls.append(1)
            return never

        clock = iter([0.0, 15.0, 30.0, 45.0])
        w = db_watchdog.Watchdog(T)

        async def sleep(_):
            pass

        await db_watchdog.watch(w, ping, ping_timeout=0.01, clock=lambda: next(clock), sleep=sleep, rounds=4)
        never.cancel()
        return w

    w = _run(scenario())
    assert w.failing_since == 0.0
    assert calls == [1]                       # one outstanding ping, never piled up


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
