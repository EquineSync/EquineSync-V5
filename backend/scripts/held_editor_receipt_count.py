#!/usr/bin/env python3
"""Read-only count: editor actions still pending, and which of them can never settle (lead, 7 Nov 2026).

An editor action that failed after its receipt was claimed stays ``pending``. For most adapters that is "not yet
confirmed": they register a recovery that completes the receipt on the next check if the effect landed. The workspace
adapters (``NO_RECOVERY``: Arena Schedule and Equipment's module actions, and Add People's invitations) register none,
so their pending receipts are held for good: "Check saved action" can't finish them and the page keeps them held.
#1213 and #1222 stop refusals made before a write from doing that, but receipts held earlier stay. This tells the
founder how many there are, where and how old, so the lead can decide whether clearing them (option B of the sizing
note) is worth building. It writes nothing and has no apply step.

FOUNDER-RUN ONLY, through ``scripts/prod_held_editor_receipt_count.sh`` in the shared notes, which reads the read-only
connection from 1Password: never put it on a command line. It imports no app code and runs under ``python -I``. It
prints barn ids, adapter and action names, rejection codes and, for module actions, the page name; never request ids,
person ids, fingerprints, form data or dates.

Per barn, adapter and action, each receipt counts in exactly one of:
- ``pending_under_5m``: a request runs for seconds, so this may still be running;
- ``pending_5m_to_1d``, ``pending_1d_or_more``: pending, by how long ago it started;
- ``pending_future`` (a start time ahead of now: clock skew) and ``pending_no_time`` (none readable);
- ``released``: rejected by #1213/#1222 as nothing saved (``module_action_not_applied``);
- ``rejected_other``: rejected with another proof; ``rejected_codes`` names them;
- ``completed``; ``other_state``.
``can_recover`` says whether the adapter settles a pending receipt on check. ``held_for_good`` in the totals adds up the
pending receipts of adapters that can't, five minutes old or more. ``by_page`` repeats those for ``workspace_module``.
``NO_RECOVERY`` restates core/editor_commands registrations without importing them: re-check it if an adapter changes.
"""
from __future__ import annotations

import json
import os
import re
import sys
import warnings
from collections import defaultdict
from datetime import datetime, timezone

COLLECTION = "registered_editor_command_receipts"
RELEASED_CODE = "module_action_not_applied"
NO_RECOVERY = frozenset({"workspace_module", "workspace_invite", "workspace_invite_action"})
PENDING = ("pending_under_5m", "pending_5m_to_1d", "pending_1d_or_more", "pending_future", "pending_no_time")
STALE = ("pending_5m_to_1d", "pending_1d_or_more", "pending_future", "pending_no_time")  # not a request still running
COUNTS = ("receipts", *PENDING, "released", "rejected_other", "completed", "other_state")
CODE = re.compile(r"^[a-z][a-z0-9_]{0,63}$")  # rejection codes are fixed constants; anything else prints as "other"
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
    seconds = (now - at).total_seconds()
    if seconds < 0:
        return "pending_future"
    return "pending_under_5m" if seconds < 300 else "pending_5m_to_1d" if seconds < 86400 else "pending_1d_or_more"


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
    codes = defaultdict(lambda: defaultdict(int))
    pages = defaultdict(lambda: defaultdict(int))
    for row in db[COLLECTION].find({}, PROJECTION):
        barn, adapter, action = _name(row.get("barn_id")), _name(row.get("adapter")), _name(row.get("action"))
        result = outcome(row, now)
        key = f"{barn} / {adapter} / {action}"
        out[key]["receipts"] += 1
        out[key][result] += 1
        if result == "rejected_other":
            code = row.get("rejection_code")
            codes[key][code if isinstance(code, str) and CODE.match(code) else "other"] += 1
        if adapter == "workspace_module" and result in PENDING:
            page = (row.get("context") or {}).get("subject_id")
            pages[f"{barn} / {_name(page)}"][result] += 1
    rows = {}
    for key, counts in sorted(out.items()):
        adapter = key.split(" / ")[1]
        rows[key] = {**{k: counts[k] for k in COUNTS}, "can_recover": adapter not in NO_RECOVERY,
                     "rejected_codes": dict(sorted(codes[key].items()))}
    held = sum(c[k] for key, c in out.items() if key.split(" / ")[1] in NO_RECOVERY for k in STALE)
    return {"by_barn_adapter_action": rows,
            "by_page": {key: {k: counts[k] for k in PENDING} for key, counts in sorted(pages.items())},
            "totals": {**{k: sum(c[k] for c in out.values()) for k in COUNTS}, "held_for_good": held}}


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
