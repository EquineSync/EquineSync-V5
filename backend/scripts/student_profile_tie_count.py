#!/usr/bin/env python3
"""Read-only count: stored ties to a student profile that the #1736 check would now refuse (issue #1736, step 3).

From #1736 on, a rider record's ``student_profile_id`` and a lesson's own are checked when they are written: the
profile must exist, must not have ended, and must be in the record's barn (core/student_profile_ties.py). Rows written
before then were stored as given. This script tells the lead how many stored ties would fail that check, per barn,
before anything is decided about them. It writes nothing and has no apply step.

LEAD-RUN, on staging first, with the read-only connection from 1Password: never put it on a command line. It imports
no app code and runs under ``python -I``. It never prints names, person ids or profile ids: only barn ids and counts.

Per barn, for ``riders`` and for ``lessons``, each row whose ``student_profile_id`` is set counts in ``tied`` and in
exactly one of the next five:
- ``stands``: a profile with that id is in the row's barn and has not ended;
- ``profile_missing``: no profile has that id;
- ``profile_other_barn``: the profile is in another barn (a row naming no barn counts here: it is in no profile's barn);
- ``profile_ended``: the profile is in the row's barn but has ended (deleted, archived, or a status of deleted,
  archived or inactive: core/rider_access.is_live_record, copied here);
- ``malformed``: the stored value is not a string.
None and "" tie nothing and are not counted. Who wrote a tie is not counted: the role a writer held then is not kept.
"""
from __future__ import annotations

import json
import os
import sys
import warnings
from collections import defaultdict

OUTCOMES = ("stands", "profile_missing", "profile_other_barn", "profile_ended", "malformed")
COUNTS = ("tied", *OUTCOMES)
COLLECTIONS = ("riders", "lessons")
ENDED_STATUSES = ("deleted", "archived", "inactive")   # core/rider_access._ENDED_PROFILE; a test keeps the two equal


def _key(value):
    return value if isinstance(value, str) and value else None


def ended(profile):
    return bool(profile.get("deleted_at") or profile.get("archived_at")
                or str(profile.get("status") or "").strip().lower() in ENDED_STATUSES)


def outcome(row, profiles):
    value = row.get("student_profile_id")
    if not isinstance(value, str):
        return "malformed"
    profile = profiles.get(value)
    if profile is None:
        return "profile_missing"
    barn = _key(row.get("barn_id"))
    if not barn or _key(profile.get("barn_id")) != barn:
        return "profile_other_barn"
    return "profile_ended" if ended(profile) else "stands"


def count(db):
    profiles = {row["id"]: row for row in db.student_profiles.find(
        {}, {"_id": 0, "id": 1, "barn_id": 1, "deleted_at": 1, "archived_at": 1, "status": 1}) if _key(row.get("id"))}
    out = defaultdict(lambda: {name: dict.fromkeys(COUNTS, 0) for name in COLLECTIONS})
    for name in COLLECTIONS:
        for row in getattr(db, name).find({}, {"_id": 0, "barn_id": 1, "student_profile_id": 1}):
            if row.get("student_profile_id") in (None, ""):
                continue
            counts = out[_key(row.get("barn_id")) or "unknown"][name]
            counts["tied"] += 1
            counts[outcome(row, profiles)] += 1
    return {"barns": {barn: counts for barn, counts in sorted(out.items())},
            "totals": {name: {k: sum(c[name][k] for c in out.values()) for k in COUNTS} for name in COLLECTIONS}}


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
