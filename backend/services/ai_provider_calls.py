"""Redacted per-request record of AI provider calls (FF-38-R013).

Each record holds the operation, requested and reported model, provider
response id, HTTP status, latency, provider-reported token usage and outcome.
It never holds prompts, source text, file names, keys or raw provider bodies.

The route opens a recording for one extraction; the extractor appends to it.
A ContextVar keeps concurrent requests apart without passing state through
every extractor signature. With no open recording, every helper is a no-op.
"""
from __future__ import annotations

import contextvars
import time
from typing import Any, Dict, List, Optional

MAX_CALLS = 6
_current: contextvars.ContextVar[Optional[List[Dict[str, Any]]]] = contextvars.ContextVar(
    "ai_provider_calls", default=None,
)


def start() -> List[Dict[str, Any]]:
    calls: List[Dict[str, Any]] = []
    _current.set(calls)
    return calls


def begin(operation: str, *, model: Optional[str] = None) -> Optional[Dict[str, Any]]:
    calls = _current.get()
    if calls is None or len(calls) >= MAX_CALLS:
        return None
    entry = {"operation": operation, "model_requested": model, "outcome": "started",
             "_started": time.monotonic()}
    calls.append(entry)
    return entry


def last() -> Optional[Dict[str, Any]]:
    calls = _current.get()
    return calls[-1] if calls else None


def finish(entry: Optional[Dict[str, Any]], *, outcome: str, http_status: Optional[int] = None) -> None:
    if entry is None:
        return
    started = entry.pop("_started", None)
    if started is not None:
        entry["latency_ms"] = int((time.monotonic() - started) * 1000)
    entry["outcome"] = outcome
    if http_status is not None:
        entry["http_status"] = int(http_status)


def _token(value: Any) -> Optional[int]:
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else None


def annotate(entry: Optional[Dict[str, Any]], body: Any) -> None:
    """Copy only identifiers and token counts from a parsed provider body."""
    if entry is None or not isinstance(body, dict):
        return
    model = body.get("model")
    if isinstance(model, str) and len(model) <= 100:
        entry["model_reported"] = model
    response_id = body.get("id")
    if isinstance(response_id, str) and len(response_id) <= 100:
        entry["provider_response_id"] = response_id
    usage = body.get("usage")
    if isinstance(usage, dict):
        tokens = {k: _token(usage.get(k)) for k in ("input_tokens", "output_tokens", "total_tokens")}
        if any(v is not None for v in tokens.values()):
            entry["usage"] = tokens


def summary(calls: Optional[List[Dict[str, Any]]]) -> List[Dict[str, Any]]:
    """Stable, storable copy (drops in-flight timing state)."""
    out = []
    for entry in calls or []:
        clean = {k: v for k, v in entry.items() if not k.startswith("_")}
        if clean.get("outcome") == "started":
            clean["outcome"] = "no_response_recorded"
        out.append(clean)
    return out


def reported_model(calls: Optional[List[Dict[str, Any]]]) -> Optional[str]:
    for entry in reversed(calls or []):
        if entry.get("model_reported"):
            return entry["model_reported"]
    return None
