#!/usr/bin/env python3
"""Staging rehearsal evidence collector (docs/STAGING_REHEARSAL_RUNBOOK.md).

Probes the staging API the way the cutover plan §3 pass criteria describe
and writes a local evidence record. It sends one readiness GET and, when UAT
credentials are supplied through the environment, one login POST followed by
an /auth/me GET after successful login. Readiness may perform a server-side
provider lookup; login may create authentication/session effects. Bind those
actions to the run's approved effect scope before invoking this collector.

Usage (from the repository root):

    python backend/scripts/rehearsal_evidence.py --api-base https://<staging-api> \\
        --release-head <git sha> --operator "<name>" --out outputs/rehearsal-YYYY-MM-DD.md

    # optional UAT login check; credentials come from the environment, never flags
    REHEARSAL_UAT_EMAIL=... REHEARSAL_UAT_PASSWORD=... python backend/scripts/rehearsal_evidence.py ...

The record is written with every manual step open; the reviewer closes each
one with its evidence reference. No token, password, or connection string is
written.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

ROOT = Path(__file__).resolve().parents[2]
BACKEND = ROOT / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from core import rehearsal_evidence as ev  # noqa: E402


def _fetch(url: str, payload: Optional[Dict[str, Any]]) -> Tuple[int, Any]:
    headers = {"Accept": "application/json"}
    data = None
    if payload and "__bearer__" in payload:
        headers["Authorization"] = f"Bearer {payload['__bearer__']}"
    elif payload is not None:
        headers["Content-Type"] = "application/json"
        data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers=headers, method="POST" if data else "GET")
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            raw = resp.read().decode("utf-8")
            return resp.status, (json.loads(raw) if raw else None)
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", errors="replace")
        try:
            return exc.code, json.loads(raw)
        except ValueError:
            return exc.code, None
    except (urllib.error.URLError, TimeoutError) as exc:
        print(f"probe failed: {url}: {exc.__class__.__name__}", file=sys.stderr)
        return 0, None


def main(argv: Optional[list] = None) -> int:
    parser = argparse.ArgumentParser(description="Collect staging rehearsal evidence (readiness and optional login; server-side effects require admission).")
    parser.add_argument("--api-base", required=True, help="staging API base URL, e.g. https://host")
    parser.add_argument("--release-head", default=None, help="git sha of release/production under test")
    parser.add_argument("--operator", default=None, help="who ran the rehearsal")
    parser.add_argument("--out", default=None, help="markdown record path (default: outputs/rehearsal-<date>.md)")
    parser.add_argument("--json", dest="json_out", default=None, help="also write the record as JSON")
    args = parser.parse_args(argv)

    probes = ev.collect(
        _fetch, api_base_url=args.api_base,
        uat_email=os.environ.get("REHEARSAL_UAT_EMAIL"), uat_password=os.environ.get("REHEARSAL_UAT_PASSWORD"),
    )
    record = ev.build_record(api_base_url=args.api_base, ready=probes["ready"], me=probes["me"],
                             release_head=args.release_head, operator=args.operator)
    out = Path(args.out) if args.out else ROOT / "outputs" / f"rehearsal-{record['generated_at'][:10]}.md"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(ev.render_markdown(record), encoding="utf-8")
    if args.json_out:
        Path(args.json_out).write_text(json.dumps(record, indent=2, sort_keys=True), encoding="utf-8")
    print(f"automated checks: {'PASS' if record['automated_passed'] else 'FAIL'}")
    for key, label in ev.READY_CHECKS:
        print(f"  {'PASS' if record['ready']['checks'][key] else 'FAIL'}  {label}")
    if record["uat_account"]["skipped"]:
        print("  SKIP  UAT login (REHEARSAL_UAT_EMAIL / REHEARSAL_UAT_PASSWORD not set)")
    else:
        for key, label in ev.ME_CHECKS:
            print(f"  {'PASS' if record['uat_account']['checks'][key] else 'FAIL'}  {label}")
    print(f"record: {out}")
    return 0 if record["automated_passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
