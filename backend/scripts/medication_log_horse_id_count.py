#!/usr/bin/env python3
"""Read-only count: medication logs with no horse id, before any backfill (lead, 7 Nov 2026).

Neither writer of ``medication_logs`` stamped ``horse_id``, so the horse ledger, which reads the store by horse id, found
no logs. New logs carry it now. This script tells the founder how many old rows a backfill would stamp from each log's
medication, per barn, and how many it couldn't. It writes nothing and has no apply step.

FOUNDER-RUN ONLY, through ``scripts/prod_medication_log_horse_id_count.sh`` in the shared notes, which reads the read-only
connection from 1Password: never put it on a command line. It imports no app code and runs under ``python -I``. It never
prints names, person ids or horse ids: only barn ids and counts.

Per barn, each log counts in ``logs`` and in exactly one of the next seven:
- ``already_stamped``: has a horse id;
- ``would_stamp``: its medication is in the same barn and names a horse that exists;
- ``medication_missing``: its medication is gone, so nothing says which horse it was;
- ``medication_other_barn``: its medication is in another barn, so a stamp would cross barns;
- ``medication_no_horse``: its medication names no horse;
- ``horse_missing``: its medication names a horse that no longer exists;
- ``horse_in_other_barn``: the horse has moved on. A stamp is still right, but the log stays in the barn that wrote it, so
  the horse's new barn won't read it.
``stamp_disagrees`` is on top of those: a stamped log whose medication names a different horse.

``merges_across_owners`` counts horses, not logs: a merged horse whose owner differs from the horse it was merged into.
The merge route only refuses that since 3 Nov 2026 (#1089). A merge moves the medications to the kept horse, so a backfill
would put the merged horse's old logs in front of the kept horse's owner. Any of these need a decision before a backfill.
"""
from __future__ import annotations

import json
import os
import sys
import warnings
from collections import defaultdict

OUTCOMES = ("already_stamped", "would_stamp", "medication_missing", "medication_other_barn", "medication_no_horse",
            "horse_missing", "horse_in_other_barn")
COUNTS = ("logs", *OUTCOMES, "stamp_disagrees", "merges_across_owners")


def _key(value):
    return value if isinstance(value, str) and value else None


def outcome(log, medication, horses):
    if _key(log.get("horse_id")):
        return "already_stamped"
    if medication is None:
        return "medication_missing"
    barn = _key(log.get("barn_id"))
    if not barn or _key(medication.get("barn_id")) != barn:
        return "medication_other_barn"
    horse_id = _key(medication.get("horse_id"))
    if not horse_id:
        return "medication_no_horse"
    if horse_id not in horses:
        return "horse_missing"
    return "would_stamp" if _key(horses[horse_id].get("barn_id")) == barn else "horse_in_other_barn"


def count(db):
    medications = {row["id"]: row for row in db.medications.find({}, {"_id": 0, "id": 1, "barn_id": 1, "horse_id": 1})
                   if _key(row.get("id"))}
    rows = db.horses.find({}, {"_id": 0, "id": 1, "barn_id": 1, "owner_id": 1, "merged_into_horse_id": 1})
    horses = {row["id"]: row for row in rows if _key(row.get("id"))}
    out = defaultdict(lambda: defaultdict(int))
    for log in db.medication_logs.find({}, {"_id": 0, "barn_id": 1, "medication_id": 1, "horse_id": 1}):
        barn = _key(log.get("barn_id")) or "unknown"
        medication = medications.get(_key(log.get("medication_id")))
        out[barn]["logs"] += 1
        out[barn][outcome(log, medication, horses)] += 1
        named = _key((medication or {}).get("horse_id"))
        out[barn]["stamp_disagrees"] += bool(_key(log.get("horse_id")) and named and named != log.get("horse_id"))
    for horse in horses.values():
        kept = horses.get(_key(horse.get("merged_into_horse_id")))
        if kept and _key(horse.get("owner_id")) != _key(kept.get("owner_id")):
            out[_key(horse.get("barn_id")) or "unknown"]["merges_across_owners"] += 1
    return {"barns": {barn: {k: counts[k] for k in COUNTS} for barn, counts in sorted(out.items())},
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
