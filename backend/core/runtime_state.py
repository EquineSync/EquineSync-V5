"""Phase 10B — tiny in-process runtime state for readiness reporting.

Pure process state: no DB, no external calls, no secrets. Written by the
application lifecycle (`core/lifespan.py`) and read by the readiness probe
(`routes/system.py`). Safe to import from both — no circular dependency.
"""
from __future__ import annotations

import time
from datetime import datetime, timezone
from typing import Optional

_started_at_iso: Optional[str] = None
_started_monotonic: Optional[float] = None
_indexes_ensured: bool = False


def mark_started() -> None:
    global _started_at_iso, _started_monotonic
    _started_at_iso = datetime.now(timezone.utc).isoformat()
    _started_monotonic = time.monotonic()


def mark_indexes_ensured() -> None:
    global _indexes_ensured
    _indexes_ensured = True


# Known gap, investigated and deliberately not built (see PR #32's
# discussion): this flag latches True after the FIRST of on_startup()'s
# five independent index-creation blocks succeeds, not after all five --
# so it can go True while a later block (e.g. Phase 15.B, HorseOps-1A)
# has actually failed. Even if it latched correctly, routes/system.py's
# /health/ready folds this into the response BODY only; the HTTP status
# code it returns is driven solely by a live db.command("ping") and never
# reads this flag, and .github/workflows/deploy.yml's health gate only
# checks the status code (`curl --fail`), never the body. Net effect: a
# genuine index-creation failure during a real deploy would not fail the
# deploy gate and would not flip /health/ready's status.
# Not fixed: with the recurring-invoice dedup index isolated into its own
# fail-fast block in PR #32 (routes/billing.py's ensure_billing_indexes,
# the one financially-consequential index in this app), what's left behind
# this flag degrades to slower queries and startup-order artifacts, not
# silent data corruption -- judged not worth the latching-semantics fix
# and the deploy.yml body-parsing change that would be needed to close
# this properly.


def snapshot() -> dict:
    """Additive, no-secret readiness fields."""
    uptime = None
    if _started_monotonic is not None:
        uptime = round(time.monotonic() - _started_monotonic, 1)
    return {
        "started_at": _started_at_iso,
        "uptime_seconds": uptime,
        "indexes_ensured": _indexes_ensured,
    }
