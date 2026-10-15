"""Observed-versus-absent metrics for the admin portal (ADM-009, P01-G).

A metric the portal could not read is **unavailable**, not zero, and a surface
that could not observe an integration is **unobserved**, not healthy. These
helpers make that distinction explicit in every payload that reports counts
or health:

* ``MetricSet.get(name, coro)`` awaits one read; on failure it logs the
  exception, records the name and returns ``None``. Callers put ``None`` in
  the payload (the UI shows "unavailable"), never a substituted 0.
* ``MetricSet.meta()`` adds ``_partial`` (kept for existing readers),
  ``_unavailable`` (the names), ``_coverage`` (observed / expected),
  ``_data_through`` and ``_generated_at``. ``_generated_at`` is when the
  attempt ran. ``_data_through`` is the time the surviving numbers describe:
  for live counts that is the same instant **only if at least one read
  succeeded**; when every read failed there is no valid observation and it is
  ``None`` (the UI says "unknown"), never the attempt time (Codex R-417-03).
* ``health_label()`` derives an integration's label from four separate
  facts: whether it is configured, whether the observation query succeeded,
  whether anything was ever observed, and whether attention is needed.
  "healthy" needs all four to be right; configuration alone never earns it.
"""
from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any, Awaitable, Dict, List, Optional, TypeVar

T = TypeVar("T")

UNAVAILABLE = "unavailable"
CONFIGURED_UNOBSERVED = "configured_unobserved"
HEALTHY = "healthy"
ATTENTION = "attention"
NOT_CONFIGURED = "not_configured"


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class MetricSet:
    """Collects which named reads failed while a payload is being assembled."""

    def __init__(self, logger: logging.Logger, scope: str):
        self._logger = logger
        self._scope = scope
        self.unavailable: List[str] = []
        self.attempted: List[str] = []

    async def get(self, name: str, coro: Awaitable[T]) -> Optional[T]:
        self.attempted.append(name)
        try:
            return await coro
        except Exception:  # noqa: BLE001 - every failure is reported as unavailable
            self._logger.exception("%s metric unavailable: %s", self._scope, name)
            self.unavailable.append(name)
            return None

    def mark_unavailable(self, name: str) -> None:
        if name not in self.attempted:
            self.attempted.append(name)
        if name not in self.unavailable:
            self.unavailable.append(name)

    @property
    def partial(self) -> bool:
        return bool(self.unavailable)

    @property
    def observed(self) -> int:
        return len(self.attempted) - len(self.unavailable)

    def meta(self, data_through: Optional[str] = None) -> Dict[str, Any]:
        """``data_through`` may name a retained valid observation; otherwise the attempt time
        stands for the reads that succeeded, and nothing stands for a run in which none did."""
        generated = now_iso()
        expected = len(self.attempted)
        if self.observed == 0:
            through = None
        else:
            through = data_through or generated
        return {
            "_partial": self.partial,
            "_unavailable": sorted(self.unavailable),
            "_coverage": {"observed": self.observed, "expected": expected},
            "_data_through": through,
            "_generated_at": generated,
        }


def health_label(*, configured: bool, observed_ok: bool, has_observation: bool, attention: bool,
                 not_configured_label: str = NOT_CONFIGURED) -> str:
    """The order matters: an unreadable observation can never report healthy."""
    if not configured:
        return not_configured_label
    if not observed_ok:
        return UNAVAILABLE
    if attention:
        return ATTENTION
    if not has_observation:
        return CONFIGURED_UNOBSERVED
    return HEALTHY


def observation(*, ok: bool, last_valid_observation_at: Optional[str], basis: str,
                unavailable: Optional[List[str]] = None) -> Dict[str, Any]:
    """What was actually observed, kept apart from what is configured."""
    return {
        "status": "ok" if ok else UNAVAILABLE,
        "last_valid_observation_at": last_valid_observation_at,
        "basis": basis,
        "unavailable": sorted(unavailable or []),
        "observed_at": now_iso(),
    }
