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

Frontend (FF-44-R001, 31 Oct 2026): from 30 Oct 19:40Z to 31 Oct 10:00Z Vercel's
production branch was ``main`` and www served unpromoted main builds; nothing noticed,
because every check read only the backend. Each frontend build now publishes its
commit at ``/version.json`` (frontend/scripts/write-version.js). With ``--frontend``
the probe also fails when:

* www's build says it came from a branch other than ``release/production``, or www
  serves the same build as the git-main preview (``--preview``): a main build is
  live, which would have caught 30 Oct on the first run;
* www's commit is not ``EXPECT_COMMIT`` (release/production's head, read by the
  workflow) more than 20 minutes after that commit (``EXPECT_COMMIT_AT``), which
  leaves Vercel time to build a promotion;
* www publishes no commit at all, when ``FRONTEND_COMMIT_REQUIRED`` is true (the
  workflow sets it since promotion 76; before that, builds had no version.json and a
  missing one was only a warning).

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
from datetime import datetime, timedelta, timezone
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
_SHA_RE = re.compile(r"[0-9a-f]{40}")
FRONTEND_TIMEOUT = 20
FRONTEND_GRACE = timedelta(minutes=20)
EXPECT_REF = "release/production"
_REF_RE = re.compile(r"[A-Za-z0-9._/-]{1,200}")
HINT_FRONTEND = ("www is not serving the promoted build: check that Vercel's production branch is"
                 " release/production, then redeploy or promote release/production's latest build"
                 " (unless www was rolled back on purpose with Vercel Instant Rollback)")

Fetch = Callable[[str, float], Tuple[Optional[int], Optional[Dict[str, Any]]]]


def fetch(url: str, timeout: float) -> Tuple[Optional[int], Optional[Dict[str, Any]]]:
    """GET ``url``: (HTTP status or None when there was no answer, JSON body or None)."""
    request = urllib.request.Request(url, headers={"Accept": "application/json",
                                                   "User-Agent": "EquineSync-readiness-probe"})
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


FRONTEND_ATTEMPTS = 2
FRONTEND_GAP = 10


def frontend_version(base: str, fetch: Fetch = fetch, timeout: float = FRONTEND_TIMEOUT,
                     attempts: int = FRONTEND_ATTEMPTS, sleep: Callable[[float], None] = time.sleep,
                     gap: float = FRONTEND_GAP) -> Tuple[Optional[str], Optional[str]]:
    """(commit, ref) a frontend publishes at /version.json; each None when missing or unrecognised.
    A missing file is answered by the single-page app's index.html, so only a JSON body counts.
    One retry absorbs a transient miss."""
    for attempt in range(attempts):
        if attempt:
            sleep(gap)
        status, body = fetch(base + "/version.json", timeout)
        if status == 200 and isinstance(body, dict):
            commit, ref = body.get("commit"), body.get("ref")
            return (commit if isinstance(commit, str) and _SHA_RE.fullmatch(commit) else None,
                    ref if isinstance(ref, str) and _REF_RE.fullmatch(ref) else None)
    return None, None


def _parse_time(value: Optional[str]) -> Optional[datetime]:
    try:
        parsed = datetime.fromisoformat((value or "").replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def check_frontend(www: Optional[str], preview: Optional[str], expected: Optional[str],
                   expected_at: Optional[datetime], now: datetime, required: bool,
                   www_ref: Optional[str] = None) -> Tuple[bool, str]:
    """(passes, message) for what www serves."""
    if www_ref and www_ref != EXPECT_REF:
        return False, f"www's build came from {www_ref}, not {EXPECT_REF}"
    if www and expected and www == expected:
        return True, f"www serves release/production ({www})"
    if www and preview and www == preview and www_ref != EXPECT_REF:   # a release/production build is never "a main build"
        return False, f"www serves the git-main preview's build ({www}), a main build, not a promotion"
    if www and expected and www != expected:
        if expected_at is not None and now - expected_at < FRONTEND_GRACE:   # a clock ahead counts as fresh
            minutes = max(0, int((now - expected_at).total_seconds() // 60))
            return True, f"pending: release/production moved {minutes} min ago; www still serves {www}"
        return False, f"www serves {www}, but release/production is {expected}"
    if not www:
        if required:
            return False, "www publishes no recognisable commit at /version.json"
        return True, "WARN: www publishes no commit yet (builds before version.json); not failing"
    return True, f"WARN: www serves {www}; release/production's head is unknown, so not compared"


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
    parser.add_argument("--frontend", help="frontend origin whose /version.json must be release/production's")
    parser.add_argument("--preview", help="the git-main preview origin, which www must never match")
    args = parser.parse_args(argv)
    if args.attempts < 1:
        raise SystemExit("--attempts must be at least 1")
    env = dict(os.environ) if env is None else env
    frontend = (args.frontend or env.get("FRONTEND_URL") or "").rstrip("/")
    preview = (args.preview or env.get("PREVIEW_URL") or "").rstrip("/")
    for origin in [o for o in (frontend, preview) if o]:   # before the backend probe, so a bad URL costs nothing
        if not _BASE_RE.fullmatch(origin):
            raise SystemExit("refusing: each URL must be an https:// origin with no path or query")
    failed = []
    for base in _bases(args.url, env):
        verdict, hints = probe(base, attempts=args.attempts, gap=args.gap, timeout=args.timeout,
                               fetch=fetch, sleep=sleep, out=out)
        if verdict != "ready":
            label = "" if verdict == "stuck" else "earlier attempt: "
            failed.append(f"{base}: {verdict}" + "".join(f" ({label}{hint})" for hint in hints))
    if frontend:
        expected = (env.get("EXPECT_COMMIT") or "").strip().lower()
        www, www_ref = frontend_version(frontend, fetch, sleep=sleep)
        ok, message = check_frontend(
            www,
            frontend_version(preview, fetch, sleep=sleep)[0] if preview else None,
            expected if _SHA_RE.fullmatch(expected) else None,
            _parse_time(env.get("EXPECT_COMMIT_AT")),
            datetime.now(timezone.utc),
            (env.get("FRONTEND_COMMIT_REQUIRED") or "").lower() in ("1", "true", "yes"),
            www_ref)
        out(f"{frontend}: {message}")
        if not ok:
            failed.append(f"{frontend}: {message} ({HINT_FRONTEND})")
    if failed:
        out("NOT READY: " + "; ".join(failed))
        return 1
    out("all ready")
    return 0


if __name__ == "__main__":
    sys.exit(main())
