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
ping, and the watchdog is started at the end of startup, just before the
closing startup ping, so a new process answers ``/live`` with 200 for nearly
the whole threshold (at least 120 s less that ping's ~30 s wait when the
database is gone). Each platform restart therefore counts as a start that
became healthy.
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
MIN_THRESHOLD = 120          # long enough that a minute-long failover or maintenance never trips it
INTERVAL = 15                # seconds between pings
PING_TIMEOUT = 10            # a ping slower than this counts as a failure
STALE_AFTER = 45             # past the driver's 30 s server selection: a ping this old may be on a
                             # half-open connection, so a second one is allowed (never more than two)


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

    def record(self, ok: bool, now: float, error: Optional[str] = None) -> None:
        if ok:
            if self.failing_since is not None:
                logger.warning("database reachable again after %d s; /api/health/live answers 200",
                               int(now - self.failing_since))
            self.failing_since = None
            self.tripped_logged = False
        elif self.failing_since is None:
            self.failing_since = now
            logger.warning("database ping failed (%s); /api/health/live fails if this lasts %d s",
                           error or "unknown", self.threshold)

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


def _retrieve(future: asyncio.Future) -> None:
    """Mark a ping's outcome as seen, whenever it finishes. Once wait_for has
    given up on a ping, shield no longer does this, and asyncio would log the
    unretrieved error (driver message, host names) at ERROR for every ping."""
    if not future.cancelled():
        future.exception()


def _start(ping: Callable[[], Awaitable[Any]]) -> asyncio.Future:
    future = asyncio.ensure_future(ping())
    future.add_done_callback(_retrieve)
    return future


async def watch(watchdog: Watchdog, ping: Callable[[], Awaitable[Any]], *,
                interval: float = INTERVAL, ping_timeout: float = PING_TIMEOUT,
                stale_after: float = STALE_AFTER,
                clock: Callable[[], float] = time.monotonic,
                sleep: Callable[[float], Awaitable[Any]] = asyncio.sleep,
                rounds: Optional[int] = None) -> None:
    """Ping forever (or ``rounds`` times), recording each outcome.

    Each ping has one budget of ``ping_timeout`` from its own start. A ping
    that has not answered within it counts as failed, every round it stays
    outstanding, and its late answer is never counted as a success. It is left
    to finish rather than started again, so slow pings never pile up behind
    the driver's own 30 s server-selection wait; only a ping older than
    ``stale_after`` (possibly stuck on a half-open connection) gets one
    successor, so at most two are in flight within one call. A ping that fails or is
    itself cancelled counts as failed. Cancelling the watchdog task always
    stops it, even when its ping is cancelled at the same moment (shutdown).
    """
    pending: Optional[asyncio.Future] = None
    stale: Optional[asyncio.Future] = None
    started = 0.0
    done_rounds = 0
    while rounds is None or done_rounds < rounds:
        ok, error = False, None
        try:
            if pending is None or pending.done():
                pending, started = _start(ping), clock()
            elif clock() - started > stale_after and (stale is None or stale.done()):
                stale, pending, started = pending, _start(ping), clock()
            await asyncio.wait_for(asyncio.shield(pending), max(0.0, ping_timeout - (clock() - started)))
            ok = True
        except asyncio.CancelledError:
            if pending is None or not pending.cancelled():
                raise  # the watchdog task itself is being cancelled (shutdown)
            error = "CancelledError"  # the ping alone was cancelled; shutdown is caught just below
        except Exception as exc:  # timeout or a failed ping; class name only, never the message
            error = type(exc).__name__
        if asyncio.current_task().cancelling():
            # Shutdown cancels the ping and this task together, so the branch
            # above can read it as a cancelled ping; and on 3.11 wait_for can
            # absorb a cancel that arrives with a result (harmless on 3.12,
            # which production runs). Either way, stop here.
            raise asyncio.CancelledError()
        watchdog.record(ok, clock(), error)
        done_rounds += 1
        await sleep(interval)
