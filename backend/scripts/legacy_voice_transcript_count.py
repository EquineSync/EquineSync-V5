#!/usr/bin/env python3
"""Read-only count: voice-transcript records kept before young riders' names were withheld at intake
(promotion checklist; AI group follow-up from the reviews of #852, 1 Nov 2026).

Since #852, a voice transcript's text and instructions have every young rider's name replaced by "the rider"
before they are hashed, stored or sent, and a transcript is typed or dictated text only. Records made before
#852 reached an environment still hold the text as typed: the job's draft output, the sealed inline source,
an uploaded transcript file, and a workflow generate command's draft body. This script tells the founder how
many there are, per barn, so they can decide on a backfill or a purge.

FOUNDER-RUN ONLY, never an app route. It needs MONGO_URL and DB_NAME, and ``--cutoff``: the time #852 was
deployed in that environment (its deploy's finish time, ISO 8601 with a zone). It never writes, never
decrypts and never reads a text field: every query projects identifiers, timestamps and presence flags only.
It prints barn ids and counts, nothing else.

    MONGO_URL=... DB_NAME=... python backend/scripts/legacy_voice_transcript_count.py --cutoff 2026-11-02T18:00:00Z

Per barn, records created before the cutoff (``*_after`` counts the same records after it, for comparison;
they should hold withheld names already):
- ``jobs``: voice-transcript draft jobs; ``jobs_with_draft_output`` of those hold a draft the model wrote from
  the raw text; ``jobs_removed`` are already deleted or discarded;
- ``inline_sources``: typed transcripts kept as sealed inline sources;
- ``uploaded_files``: transcript files uploaded to private AI storage (not accepted since #852);
- ``workflow_commands``: workflow generate commands whose kept draft body is a voice transcript.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from collections import defaultdict
from datetime import datetime, timezone

JOBS, SOURCES, COMMANDS = "ai_draft_jobs", "ai_draft_sources", "ai_workflow_commands"
VOICE = "voice_transcript"
FIELDS = ("jobs", "jobs_with_draft_output", "jobs_removed", "inline_sources", "uploaded_files", "workflow_commands")


def _when(value):
    """A stored created_at (ISO string or datetime) as an aware datetime, or None when it can't be read."""
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    if isinstance(value, str):
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
        return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)
    return None


def _present(field):
    return {"$ne": [{"$ifNull": [f"${field}", None]}, None]}


def _rows(db, collection, match, flags):
    """Identifiers, created_at and presence flags only: no text field leaves the database."""
    return db[collection].aggregate([
        {"$match": match},
        {"$project": {"_id": 0, "barn_id": 1, "created_at": 1, **{name: expr for name, expr in flags.items()}}},
    ])


def count(db, cutoff):
    out = defaultdict(lambda: defaultdict(int))

    def bump(row, name):
        when = _when(row.get("created_at"))
        if when is None:
            key = f"{name}_undated"
        else:
            key = name if when < cutoff else f"{name}_after"
        out[row.get("barn_id") or "unknown"][key] += 1
        return when is not None and when < cutoff

    removed = {"$or": [_present("deleted_at"), _present("discarded_at"), {"$in": ["$status", ["deleted", "discarded"]]}]}
    for row in _rows(db, JOBS, {"source_type": VOICE}, {"has_draft": _present("draft_result"), "removed": removed}):
        if bump(row, "jobs"):
            if row.get("has_draft"):
                out[row.get("barn_id") or "unknown"]["jobs_with_draft_output"] += 1
            if row.get("removed"):
                out[row.get("barn_id") or "unknown"]["jobs_removed"] += 1
    for row in _rows(db, SOURCES, {"source_type": VOICE}, {"uploaded": _present("storage_key")}):
        bump(row, "uploaded_files" if row.get("uploaded") else "inline_sources")
    for row in _rows(db, COMMANDS, {"action": "generate", "draft_body.source_type": VOICE}, {}):
        bump(row, "workflow_commands")

    barns = {barn: dict(sorted(counts.items())) for barn, counts in sorted(out.items())}
    totals = defaultdict(int)
    for counts in barns.values():
        for key, value in counts.items():
            totals[key] += value
    return {"cutoff": cutoff.isoformat(), "barns": barns,
            "totals": {**{k: totals.get(k, 0) for k in FIELDS}, **{k: v for k, v in sorted(totals.items()) if k not in FIELDS}}}


def parse_cutoff(value):
    """The deploy time: a zone is required, so a local wall-clock time can't shift the split by hours."""
    try:
        when = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except (AttributeError, ValueError):
        when = None
    if when is None or when.tzinfo is None:
        raise argparse.ArgumentTypeError("give the cutoff as ISO 8601 with a zone, e.g. 2026-11-02T18:00:00Z")
    return when


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--cutoff", required=True, type=parse_cutoff,
                        help="when #852 was deployed in this environment (ISO 8601 with a zone)")
    args = parser.parse_args(argv)
    url, name = os.environ.get("MONGO_URL"), os.environ.get("DB_NAME")
    if not url or not name:
        print("Set MONGO_URL and DB_NAME", file=sys.stderr)
        return 2
    from pymongo import MongoClient
    client = MongoClient(url, serverSelectionTimeoutMS=8000)
    try:
        print(json.dumps(count(client[name], args.cutoff), indent=2, sort_keys=True))
    except Exception as exc:  # never echo a value
        print(f"Count failed: {type(exc).__name__}", file=sys.stderr)
        return 1
    finally:
        client.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
