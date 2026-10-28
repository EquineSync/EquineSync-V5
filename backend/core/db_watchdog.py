"""FF-44-R006: let the platform restart an instance whose database connection is stuck.

On 28 Oct 2026, after the M0 to M10 cluster change, the production process
kept its old replica-set topology (pymongo re-reads the SRV record only for
sharded clusters) and answered every database call with a 30 s
server-selection timeout for 2 h 13 min. A restart fixed it at once. Render
restarts an instance after 60 s of failed health checks, but it checks
``/api/health/live``, which deliberately never touches the database, so it
stayed 200 the whole time.

This watchdog pings the database in the background and remembers when the
current run of failures began. ``/api/health/live`` asks ``stuck()``, which
reads that memory only and never calls the database. It is true once the
database has been unreachable continuously for ``LIVENESS_DB_STUCK_SECONDS``
(default 300); any successful ping resets it. A brief blip (an election, Atlas
maintenance) never trips it.

Dormant unless ``ENABLE_LIVENESS_DB_WATCHDOG`` is true (founder decision,
28 Oct: staging first, production on the founder's go). When it is off,
nothing is armed and ``stuck()`` is always False, so ``/live`` behaves exactly
as before.

Start-up grace is structural: the failure clock starts at the first failed
ping, and the watchdog starts only after startup completes, so a new process
answers ``/live`` with 200 for at least the threshold. Each platform restart
therefore counts as a start that became healthy.
"""
from __future__ import annotations

import asyncio
import logging
import os
import time
from typing import Any, Awaitable, Callable, Mapping, Optional

logger = logging.getLogger(__name__)

SWITCH = "ENABLE_LIVENESS_DB_WATCHDOG"
THRESHOLD_ENV = "LIVENESS_DB_STUCK_SECONDS"
DEFAULT_THRESHOLD = 300
MIN_THRESHOLD = 60           # never shorter than the platform's own 60 s restart window
INTERVAL = 15                # seconds between pings
PING_TIMEOUT = 10            # a ping slower than this counts as a failure


def enabled(env: Optional[Mapping[str, str]] = None) -> bool:
    e = os.environ if env is None else env
    return (e.get(SWITCH) or "false").lower() in ("1", "true", "yes")


def threshold(env: Optional[Mapping[str, str]] = None) -> int:
    e = os.environ if env is None else env
    try:
        value = int((e.get(THRESHOLD_ENV) or "").strip())
    except ValueError:
        return DEFAULT_THRESHOLD
    return max(value, MIN_THRESHOLD)


class Watchdog:
    def __init__(self, threshold_seconds: int):
        self.threshold = threshold_seconds
        self.failing_since: Optional[float] = None
        self.tripped_logged = False

    def record(self, ok: bool, now: float) -> None:
        if ok:
            if self.tripped_logged:
                logger.warning("database reachable again; /api/health/live answers 200")
            self.failing_since = None
            self.tripped_logged = False
        elif self.failing_since is None:
            self.failing_since = now

    def stuck(self, now: float) -> bool:
        return self.failing_since is not None and now - self.failing_since >= self.threshold


_armed: Optional[Watchdog] = None


def arm(threshold_seconds: int) -> Watchdog:
    global _armed
    _armed = Watchdog(threshold_seconds)
    return _armed


def disarm() -> None:
    global _armed
    _armed = None


def stuck(clock: Callable[[], float] = time.monotonic) -> bool:
    """Memory only: never calls the database. False when the watchdog is not armed."""
    watchdog = _armed
    if watchdog is None:
        return False
    now = clock()
    if not watchdog.stuck(now):
        return False
    if not watchdog.tripped_logged:
        watchdog.tripped_logged = True
        logger.error("database unreachable for %d s; /api/health/live now fails so the platform restarts "
                     "this instance", int(now - watchdog.failing_since))
    return True


async def watch(watchdog: Watchdog, ping: Callable[[], Awaitable[Any]], *,
                interval: float = INTERVAL, ping_timeout: float = PING_TIMEOUT,
                clock: Callable[[], float] = time.monotonic,
                sleep: Callable[[float], Awaitable[Any]] = asyncio.sleep,
                rounds: Optional[int] = None) -> None:
    """Ping forever (or ``rounds`` times), recording each outcome.

    A ping slower than ``ping_timeout`` counts as failed, but it is left to
    finish rather than started again, so slow pings never pile up behind the
    driver's own 30 s server-selection wait.
    """
    pending: Optional[asyncio.Future] = None
    done_rounds = 0
    while rounds is None or done_rounds < rounds:
        if pending is None or pending.done():
            pending = asyncio.ensure_future(ping())
        try:
            await asyncio.wait_for(asyncio.shield(pending), ping_timeout)
            ok = True
        except asyncio.CancelledError:
            raise
        except Exception:
            ok = False
        if pending.done() and not pending.cancelled():
            pending.exception()  # mark a failed ping's error as retrieved
        watchdog.record(ok, clock())
        done_rounds += 1
        await sleep(interval)
