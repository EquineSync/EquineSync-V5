"""Readiness probe for a deployed API (FF-44-R006).

On 28 Oct 2026 production answered ``/api/health/live`` with 200 for two hours
while ``/api/health/ready`` returned 503 "database unreachable": the running
process kept a stale database topology after the cluster tier change. Render
health-checks ``/live`` (which by design never touches the database), so the
instance was never restarted, and nothing polls ``/ready``, so nobody was told.

This script is that poll. For each base URL it reads ``/live`` and ``/ready``
and classifies the service:

* ``ready``: readiness answered 200 with ``status`` ok;
* ``stuck``: the process answers liveness but is not ready (the 28 Oct shape);
* ``down``: liveness does not answer either.

A service passes if any attempt is ``ready``; attempts are spaced apart so a
single blip (a deploy swap, a primary election) does not alert. The exit code
is 0 when every service passed and 1 otherwise, so a scheduled CI job fails
and the platform's failure notification is the alert.

Only allowlisted, shape-checked fields are printed: HTTP codes, the readiness
``status`` and ``database`` words, ``started_at``, and counts. Response bodies
are never echoed. Standard library only, so CI needs no install step.

Usage::

    python backend/scripts/readiness_probe.py --url https://api.example.com
    PROBE_URLS="https://a.example https://b.example" python backend/scripts/readiness_probe.py
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

LIVE_PATH = "/api/health/live"
READY_PATH = "/api/health/ready"

# Readiness waits out the driver's 30 s server-selection timeout before it
# answers 503, so the read timeout must be longer than that.
DEFAULT_TIMEOUT = 45
DEFAULT_ATTEMPTS = 2
DEFAULT_GAP = 60

_KNOWN_WORDS = {"ok", "degraded", "connected", "unreachable"}
_ISO_RE = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d+)?(\+00:00|Z)")
_BASE_RE = re.compile(r"https://[A-Za-z0-9.-]+(:\d+)?")

Fetch = Callable[[str, float], Tuple[Optional[int], Optional[Dict[str, Any]]]]


def fetch(url: str, timeout: float) -> Tuple[Optional[int], Optional[Dict[str, Any]]]:
    """GET ``url``: (HTTP status or None when there was no answer, JSON body or None)."""
    request = urllib.request.Request(url, headers={"Accept": "application/json",
                                                   "User-Agent": "equinesync-readiness-probe"})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            status, raw = response.status, response.read()
    except urllib.error.HTTPError as error:  # 4xx/5xx still carry a body
        status = error.code
        try:
            raw = error.read()
        except Exception:  # the body read can time out or reset too: keep the status
            return status, None
    except Exception:  # timeout, refused, DNS: no answer
        return None, None
    try:
        body = json.loads(raw)
    except Exception:
        body = None
    return status, body if isinstance(body, dict) else None


def classify(live_status: Optional[int], ready_status: Optional[int],
             ready_body: Optional[Dict[str, Any]]) -> str:
    if ready_status == 200 and isinstance(ready_body, dict) and ready_body.get("status") == "ok":
        return "ready"
    if live_status is not None and 200 <= live_status < 300:
        return "stuck"
    return "down"


def _word(value: Any) -> str:
    return value if isinstance(value, str) and value in _KNOWN_WORDS else "-"


def summarize(ready_body: Optional[Dict[str, Any]]) -> str:
    """Allowlisted fields only; anything of an unexpected shape prints as '-'."""
    body = ready_body if isinstance(ready_body, dict) else {}
    started = body.get("started_at")
    started = started if isinstance(started, str) and _ISO_RE.fullmatch(started) else "-"
    failed_blocks = body.get("index_blocks_failed")
    jobs = body.get("job_failures")
    return (f"status={_word(body.get('status'))} database={_word(body.get('database'))} "
            f"started_at={started} "
            f"index_blocks_failed={len(failed_blocks) if isinstance(failed_blocks, list) else '-'} "
            f"failing_jobs={len(jobs) if isinstance(jobs, dict) else '-'}")


HINT_STALE_DATABASE = ("alive but the database is unreachable: a same-commit restart of the instance is the"
                       " known fix for a stale database connection (docs/OPERATIONAL_INCIDENT_OWNERSHIP.md)")
HINT_INDEX_BLOCK = ("a startup index or integrity block failed: do not restart blindly, see"
                    " docs/DEPLOY_PIPELINE.md")


def _hint(verdict: str, ready_body: Optional[Dict[str, Any]]) -> Optional[str]:
    if verdict != "stuck" or not isinstance(ready_body, dict):
        return None
    if ready_body.get("database") == "unreachable":
        return HINT_STALE_DATABASE
    if isinstance(ready_body.get("index_blocks_failed"), list) and ready_body["index_blocks_failed"]:
        return HINT_INDEX_BLOCK
    return None


def probe(base: str, *, attempts: int = DEFAULT_ATTEMPTS, gap: float = DEFAULT_GAP,
          timeout: float = DEFAULT_TIMEOUT, fetch: Fetch = fetch,
          sleep: Callable[[float], None] = time.sleep, out=print) -> Tuple[str, List[str]]:
    """Probe one service: ('ready', []) if any attempt was ready, else the last
    verdict and the hints any attempt produced (so a stuck-then-down run still
    says what the stuck attempt showed)."""
    verdict, hints = "down", []
    for attempt in range(1, attempts + 1):
        if attempt > 1:
            sleep(gap)
        live_status, _ = fetch(base + LIVE_PATH, timeout)
        ready_status, ready_body = fetch(base + READY_PATH, timeout)
        verdict = classify(live_status, ready_status, ready_body)
        out(f"{base} attempt {attempt}/{attempts}: {verdict} | live={live_status or 'no answer'} "
            f"ready={ready_status or 'no answer'} | {summarize(ready_body)}")
        if verdict == "ready":
            return verdict, []
        hint = _hint(verdict, ready_body)
        if hint and hint not in hints:
            hints.append(hint)
    return verdict, hints


def _bases(cli: Sequence[str], env: Dict[str, str]) -> List[str]:
    raw = list(cli) or (env.get("PROBE_URLS") or "").split()
    bases = []
    for value in raw:
        value = value.strip().rstrip("/")
        if not _BASE_RE.fullmatch(value):
            raise SystemExit("refusing: each URL must be an https:// origin with no path or query")
        bases.append(value)
    if not bases:
        raise SystemExit("no URL given: pass --url or set PROBE_URLS")
    return bases


def main(argv: Optional[Sequence[str]] = None, env: Optional[Dict[str, str]] = None,
         fetch: Fetch = fetch, sleep: Callable[[float], None] = time.sleep, out=print) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--url", action="append", default=[], help="service origin; repeatable")
    parser.add_argument("--attempts", type=int, default=DEFAULT_ATTEMPTS)
    parser.add_argument("--gap", type=float, default=DEFAULT_GAP, help="seconds between attempts")
    parser.add_argument("--timeout", type=float, default=DEFAULT_TIMEOUT)
    args = parser.parse_args(argv)
    if args.attempts < 1:
        raise SystemExit("--attempts must be at least 1")
    env = dict(os.environ) if env is None else env
    failed = []
    for base in _bases(args.url, env):
        verdict, hints = probe(base, attempts=args.attempts, gap=args.gap, timeout=args.timeout,
                               fetch=fetch, sleep=sleep, out=out)
        if verdict != "ready":
            label = "" if verdict == "stuck" else "earlier attempt: "
            failed.append(f"{base}: {verdict}" + "".join(f" ({label}{hint})" for hint in hints))
    if failed:
        out("NOT READY: " + "; ".join(failed))
        return 1
    out("all ready")
    return 0


if __name__ == "__main__":
    sys.exit(main())
