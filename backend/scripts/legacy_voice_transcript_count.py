#!/usr/bin/env python3
"""Read-only count: voice-transcript records kept before young riders' names were withheld at intake
(promotion checklist; AI group follow-up from the reviews of #852, 1 Nov 2026).

Since #852, a voice transcript's text and instructions have every young rider's name replaced by "the rider"
before they are hashed, stored or sent, and a transcript is typed or dictated text only. Since #851, a care
handoff's quote is redacted as it is recorded on a daily check. Records made before those changes reached an
environment still hold the text as typed. This script tells the founder how many there are, per barn, so they
can decide on a backfill or a purge.

FOUNDER-RUN ONLY, never an app route. It needs MONGO_URL and DB_NAME, and two cutoffs, each the finish time of
the deploy that brought the change to that environment (ISO 8601 with a zone): ``--cutoff`` for #852 and
``--care-cutoff`` for #851. It never writes, never decrypts and never reads a text field: every query projects
identifiers, timestamps and presence flags only, reads from a secondary where there is one, and is bounded in
time. It prints barn ids and counts; on failure, only the error's type name.

    MONGO_URL=... DB_NAME=... python backend/scripts/legacy_voice_transcript_count.py \\
        --cutoff 2026-11-02T18:00:00Z --care-cutoff 2026-11-02T18:00:00Z

Per barn, records created before their cutoff (``<name>_after`` counts the same kind after it, for comparison;
``<name>_undated`` those with no readable ``created_at``):
- ``jobs``: voice-transcript draft jobs; ``jobs_with_draft_output`` of those hold a draft the model wrote from
  the raw text; ``jobs_with_save_receipt`` keep the saved records' names in their receipt; ``jobs_removed`` are
  themselves deleted or discarded (the text is still stored either way; a job whose source or workflow review
  was removed is counted as not removed here);
- ``saved_records``: inventory items and repair tickets saved officially from a transcript (their names were
  written from the model's output; a workflow's review receipts in ``ai_draft_reviews`` repeat those names).
  Split by the source job's ``created_at``, not the save time: a draft generated before the cutoff and saved
  after it was still written from the raw text;
- ``inline_sources``: typed transcripts kept sealed (``inline_original``); ``uploaded_files``: transcript files
  uploaded to private AI storage (not accepted since #852); ``sources_without_text``: an inline source sealed
  before custody existed, or an upload never completed;
- ``workflow_generate_commands``: workflow generate commands whose kept draft body holds a transcript's text or
  instructions;
- ``workflows_with_output``: workflows with a transcript source and generated units (the model's output and the
  reviewed fields, which can repeat the raw text); ``workflow_outcome_commands``: their confirm and cancel
  commands whose outcomes keep a saved record's name (a review command keeps no text). Both split by the
  workflow's ``created_at``, which errs towards "before" for a workflow generated after the cutoff;
- ``care_handoff_checks`` (split at ``--care-cutoff``): daily checks recorded from a transcript care handoff,
  which keep the quote in the check's notes and provenance; each may also have audit and alert copies;
- ``reviewer_notes_raw`` (no cutoff): workflow confirm commands of any source type that kept the reviewer's
  note as typed, before #862 kept only its hash.

Each line counts the records that hold that kind of copy, so one record can appear on two lines (a confirm
command with a raw note is in ``workflow_outcome_commands`` and ``reviewer_notes_raw``).
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import warnings
from collections import defaultdict
from datetime import datetime, timezone

VOICE = "voice_transcript"
CARE_HANDOFF_KINDS = ["feed_completed", "observation"]  # core/ai_care_handoffs.KINDS
SAVED_COLLECTIONS = ("inventory", "ai_work_repair_tickets")  # routes/ai_assistant.AI_OFFICIAL_SAVE_COLLECTIONS
FIELDS = ("jobs", "jobs_with_draft_output", "jobs_with_save_receipt", "jobs_removed", "saved_records", "inline_sources",
          "uploaded_files", "sources_without_text", "workflow_generate_commands", "workflows_with_output",
          "workflow_outcome_commands", "care_handoff_checks", "reviewer_notes_raw")
MAX_TIME_MS = 300_000


def _when(value):
    """A stored created_at (ISO string or datetime) as an aware datetime, or None when it can't be read."""
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)  # BSON dates come back naive UTC
    if isinstance(value, str):
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
        return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)
    return None


def _present(field):
    return {"$ne": [{"$ifNull": [f"${field}", None]}, None]}


def _string(field):
    return {"$eq": [{"$type": f"${field}"}, "string"]}


def _rows(db, collection, match, flags=None, keep=("barn_id", "created_at")):
    """Identifiers, created_at and presence flags only: no text field leaves the database."""
    return db[collection].aggregate([
        {"$match": match},
        {"$project": {"_id": 0, **{k: 1 for k in keep}, **(flags or {})}},
    ], maxTimeMS=MAX_TIME_MS)


def count(db, cutoff, care_cutoff):
    out = defaultdict(lambda: defaultdict(int))

    def bump(row, name, limit=cutoff, at=None):
        """Counts the row on its side of the cutoff (by ``at`` when given); True when it is before it."""
        when = _when(row.get("created_at") if at is None else at)
        key = f"{name}_undated" if when is None else name if when < limit else f"{name}_after"
        out[row.get("barn_id") or "unknown"][key] += 1
        return when is not None and when < limit

    removed = {"$or": [_present("deleted_at"), _present("discarded_at"), {"$in": ["$status", ["deleted", "discarded"]]}]}
    job_times = {}  # job id -> created_at, kept in memory to split saved records; never printed
    for row in _rows(db, "ai_draft_jobs", {"source_type": VOICE},
                     {"has_draft": _present("draft_result"), "has_receipt": _present("save_receipt"), "removed": removed},
                     keep=("id", "barn_id", "created_at")):
        job_times[row.get("id")] = row.get("created_at")
        if bump(row, "jobs"):
            barn = out[row.get("barn_id") or "unknown"]
            for flag, key in (("has_draft", "jobs_with_draft_output"), ("has_receipt", "jobs_with_save_receipt"),
                              ("removed", "jobs_removed")):
                if row.get(flag):
                    barn[key] += 1

    for collection in SAVED_COLLECTIONS:
        for row in _rows(db, collection, {"ai_assisted": True, "source_type": VOICE},
                         keep=("barn_id", "created_at", "source_draft_job_id")):
            bump(row, "saved_records", at=job_times.get(row.get("source_draft_job_id"), row.get("created_at")))

    for row in _rows(db, "ai_draft_sources", {"source_type": VOICE},
                     {"sealed": _present("inline_original"), "stored": _present("storage_key"),
                      "uploaded": {"$eq": ["$status", "uploaded"]}}):
        if row.get("stored"):
            bump(row, "uploaded_files" if row.get("uploaded") else "sources_without_text")
        else:
            bump(row, "inline_sources" if row.get("sealed") else "sources_without_text")

    for row in _rows(db, "ai_workflow_commands", {"action": "generate", "draft_body.source_type": VOICE,
                                                  "$or": [{"draft_body.source_text": {"$type": "string"}},
                                                          {"draft_body.prompt": {"$type": "string"}}]}):
        bump(row, "workflow_generate_commands")

    workflow_times = {}  # workflow id -> created_at, in memory only; never printed
    for row in _rows(db, "ai_workflows", {"sources.source_type": VOICE},
                     {"has_units": {"$gt": [{"$size": {"$ifNull": ["$units", []]}}, 0]}}, keep=("id", "barn_id", "created_at")):
        workflow_times[row.get("id")] = row.get("created_at")
        if row.get("has_units"):
            bump(row, "workflows_with_output")
    if workflow_times:
        for row in _rows(db, "ai_workflow_commands", {"workflow_id": {"$in": list(workflow_times)},
                                                      "action": {"$in": ["confirm", "cancel"]},
                                                      "outcomes.receipt.saved_record": {"$exists": True}},
                         keep=("barn_id", "created_at", "workflow_id")):
            bump(row, "workflow_outcome_commands", at=workflow_times.get(row.get("workflow_id")))

    for row in _rows(db, "horse_daily_check_logs", {"ai_care_review.kind": {"$in": CARE_HANDOFF_KINDS},
                                                    "ai_care_review.source_job_id": {"$exists": True}}):
        bump(row, "care_handoff_checks", care_cutoff)

    for row in _rows(db, "ai_workflow_commands", {"action": "confirm", "reviewer_note": {"$type": "string"}},
                     {"blank": {"$eq": [{"$trim": {"input": "$reviewer_note"}}, ""]}}):
        if not row.get("blank"):
            out[row.get("barn_id") or "unknown"]["reviewer_notes_raw"] += 1

    barns = {barn: dict(sorted(counts.items())) for barn, counts in sorted(out.items())}
    totals = defaultdict(int)
    for counts in barns.values():
        for key, value in counts.items():
            totals[key] += value
    return {"cutoff": cutoff.isoformat(), "care_cutoff": care_cutoff.isoformat(), "barns": barns,
            "totals": {**{k: totals.get(k, 0) for k in FIELDS}, **{k: v for k, v in sorted(totals.items()) if k not in FIELDS}}}


def parse_cutoff(value):
    """A deploy time: a zone is required, so a local wall-clock time can't shift the split by hours."""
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
    parser.add_argument("--care-cutoff", required=True, type=parse_cutoff,
                        help="when #851 was deployed in this environment (ISO 8601 with a zone)")
    args = parser.parse_args(argv)
    url, name = os.environ.get("MONGO_URL"), os.environ.get("DB_NAME")
    if not url or not name:
        print("Set MONGO_URL and DB_NAME", file=sys.stderr)
        return 2
    client = None
    try:  # the client parses the URL, and a malformed one can quote part of it: built inside, reported by type only
        from pymongo import MongoClient
        with warnings.catch_warnings():  # pymongo warns about a bad URL option by quoting its value
            warnings.simplefilter("ignore")
            client = MongoClient(url, serverSelectionTimeoutMS=8000, readPreference="secondaryPreferred")
        print(json.dumps(count(client[name], args.cutoff, args.care_cutoff), indent=2, sort_keys=True))
    except Exception as exc:  # never echo a value
        print(f"Count failed: {type(exc).__name__}", file=sys.stderr)
        return 1
    finally:
        if client is not None:
            client.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
