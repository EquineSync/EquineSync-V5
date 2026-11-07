#!/usr/bin/env python3
"""Read-only count: editor actions held for good, before deciding whether to clear any (lead, 7 Nov 2026).

An editor action that failed after its receipt was claimed stays ``pending``: "Check saved action" can't finish it, and
the person's page keeps that action held. #1213 and #1222 stop refusals made before a write from doing that on Arena
Schedule, Equipment and Add People, but receipts held before them stay held. This script tells the founder how many
there are, where and how old, so the lead can decide whether clearing them (option B of the sizing note) is worth
building. It writes nothing and has no apply step.

FOUNDER-RUN ONLY, through ``scripts/prod_held_editor_receipt_count.sh`` in the shared notes, which reads the read-only
connection from 1Password: never put it on a command line. It imports no app code and runs under ``python -I``. It
prints barn ids, adapter and action names, and for module actions the page name; never request ids, person ids,
fingerprints, form data or dates.

Per barn, adapter and action, each receipt counts in exactly one of:
- ``pending_under_1h``, ``pending_1h_to_1d``, ``pending_over_1d``: held, by how long ago it started. Under an hour may
  still be running;
- ``pending_no_time``: held, with no readable start time;
- ``released``: rejected by #1213/#1222 as nothing saved (``module_action_not_applied``);
- ``rejected_other``: rejected with another proof (an invoice or lesson no-effect);
- ``completed``;
- ``other_state``: any other state.
``by_page`` repeats the held counts for ``workspace_module`` by page (``arena-schedule``, ``equipment``).
"""
from __future__ import annotations

import json
import os
import sys
import warnings
from collections import defaultdict
from datetime import datetime, timezone

COLLECTION = "registered_editor_command_receipts"
RELEASED_CODE = "module_action_not_applied"
HELD = ("pending_under_1h", "pending_1h_to_1d", "pending_over_1d", "pending_no_time")
COUNTS = ("receipts", *HELD, "released", "rejected_other", "completed", "other_state")
PROJECTION = {"_id": 0, "barn_id": 1, "adapter": 1, "action": 1, "state": 1, "rejection_code": 1, "started_at": 1,
              "context.subject_id": 1}


def _name(value):
    return value if isinstance(value, str) and value else "unknown"


def _age_band(started, now):
    if not isinstance(started, str):
        return "pending_no_time"
    try:
        at = datetime.fromisoformat(started)  # Python 3.11 reads a trailing Z
    except ValueError:
        return "pending_no_time"
    if at.tzinfo is None:
        at = datetime.combine(at.date(), at.time(), tzinfo=timezone.utc)  # no zone: read as UTC
    hours = (now - at).total_seconds() / 3600
    return "pending_under_1h" if hours < 1 else "pending_1h_to_1d" if hours < 24 else "pending_over_1d"


def outcome(row, now):
    state = row.get("state")
    if state == "pending":
        return _age_band(row.get("started_at"), now)
    if state == "rejected":
        return "released" if row.get("rejection_code") == RELEASED_CODE else "rejected_other"
    return "completed" if state == "completed" else "other_state"


def count(db, now=None):
    now = now or datetime.now(timezone.utc)
    out = defaultdict(lambda: defaultdict(int))
    pages = defaultdict(lambda: defaultdict(int))
    for row in db[COLLECTION].find({}, PROJECTION):
        barn, adapter, action = _name(row.get("barn_id")), _name(row.get("adapter")), _name(row.get("action"))
        result = outcome(row, now)
        key = f"{barn} / {adapter} / {action}"
        out[key]["receipts"] += 1
        out[key][result] += 1
        if adapter == "workspace_module" and result in HELD:
            page = (row.get("context") or {}).get("subject_id")
            pages[f"{barn} / {_name(page)}"][result] += 1
    return {"by_barn_adapter_action": {key: {k: counts[k] for k in COUNTS} for key, counts in sorted(out.items())},
            "by_page": {key: {k: counts[k] for k in HELD} for key, counts in sorted(pages.items())},
            "totals": {k: sum(c[k] for c in out.values()) for k in COUNTS}}


def main() -> int:
    from pymongo import MongoClient
    url, name = os.environ.get("MONGO_URL"), os.environ.get("DB_NAME")
    if not url or not name:
        print("Set MONGO_URL and DB_NAME", file=sys.stderr)
        return 2
    client = None
    try:  # a client parses the URL and can quote part of it: reported by type only
        with warnings.catch_warnings():  # pymongo warns about a bad URL option by quoting its value
            warnings.simplefilter("ignore")
            client = MongoClient(url, serverSelectionTimeoutMS=5000)
        print(json.dumps(count(client[name]), indent=2, sort_keys=True))
    except Exception as exc:  # never echo a value
        print(f"Count failed: {type(exc).__name__}", file=sys.stderr)
        return 1
    finally:
        if client is not None:
            client.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
