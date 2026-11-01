"""backend/scripts/legacy_voice_transcript_count.py: the founder's read-only count of voice-transcript records kept
before #852 (and, for care handoffs, #851) withheld young riders' names (AI group, 1 Nov 2026). Real Mongo, one
database per test."""
import argparse
import asyncio
import json
import os
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import legacy_voice_transcript_count as counter  # noqa: E402

CUTOFF = datetime(2026, 11, 2, 18, 0, tzinfo=timezone.utc)
CARE_CUTOFF = datetime(2026, 11, 1, 12, 0, tzinfo=timezone.utc)
BEFORE, AFTER = "2026-10-20T09:00:00+00:00", "2026-11-03T09:00:00+00:00"
BETWEEN = "2026-11-01T20:00:00+00:00"  # after the care cutoff, before the intake cutoff
RAW = "Mia Lowe left the arena gate open"
SECRET = "S3cr/etPw"


def seed(db):
    db.ai_draft_jobs.insert_many([
        {"id": "j1", "barn_id": "barn-a", "user_id": "u-groom", "source_type": "voice_transcript", "created_at": BEFORE,
         "draft_result": {"items": [{"name": RAW}]}, "save_receipt": {"saved_records": [{"name": RAW}]}},
        {"id": "j2", "barn_id": "barn-a", "user_id": "u-groom", "source_type": "voice_transcript", "created_at": BEFORE,
         "draft_result": None, "deleted_at": "2026-10-21T00:00:00+00:00"},
        {"id": "j3", "barn_id": "barn-a", "user_id": "u-groom", "source_type": "voice_transcript", "created_at": AFTER},
        {"id": "j4", "barn_id": "barn-a", "user_id": "u-groom", "source_type": "invoice", "created_at": BEFORE,
         "draft_result": {"items": [{"name": RAW}]}},
        # A BSON date comes back naive and is UTC: 15:00 UTC is before 18:00 UTC (read as Central time it would be after).
        {"id": "j5", "barn_id": "barn-b", "user_id": "u-mgr", "source_type": "voice_transcript",
         "created_at": datetime(2026, 11, 2, 15, 0), "status": "discarded"},
        {"id": "j6", "barn_id": "barn-b", "user_id": "u-mgr", "source_type": "voice_transcript"},
    ])
    db.inventory.insert_many([
        # Saved after the cutoff from a job made before it: written from the raw text, so counted before.
        {"id": "i1", "barn_id": "barn-a", "ai_assisted": True, "source_type": "voice_transcript", "name": RAW,
         "source_draft_job_id": "j1", "created_at": AFTER},
        {"id": "i2", "barn_id": "barn-a", "ai_assisted": True, "source_type": "invoice", "name": RAW, "created_at": BEFORE},
        {"id": "i3", "barn_id": "barn-a", "name": "typed by hand", "source_type": "voice_transcript", "created_at": BEFORE},
    ])
    db.ai_work_repair_tickets.insert_many([
        {"id": "t1", "barn_id": "barn-a", "ai_assisted": True, "source_type": "voice_transcript", "name": RAW,
         "source_draft_job_id": "j3", "created_at": AFTER},
    ])
    db.ai_draft_sources.insert_many([
        {"id": "s1", "barn_id": "barn-a", "source_type": "voice_transcript", "created_at": BEFORE, "status": "inline_ready",
         "storage_key": None, "inline_original": {"ciphertext": "sealed"}},
        {"id": "s2", "barn_id": "barn-a", "source_type": "voice_transcript", "created_at": BEFORE, "status": "uploaded",
         "storage_key": "ai/barn-a/s2"},
        {"id": "s3", "barn_id": "barn-a", "source_type": "barn_walk", "created_at": BEFORE, "storage_key": None,
         "inline_original": {"ciphertext": "sealed"}},
        {"id": "s4", "barn_id": "barn-b", "source_type": "voice_transcript", "created_at": AFTER, "status": "inline_ready",
         "storage_key": None, "inline_original": {"ciphertext": "sealed"}},
        {"id": "s5", "barn_id": "barn-a", "source_type": "voice_transcript", "created_at": BEFORE, "status": "inline_ready",
         "storage_key": None},  # sealed before custody existed: no text kept
        {"id": "s6", "barn_id": "barn-a", "source_type": "voice_transcript", "created_at": BEFORE, "status": "upload_pending",
         "storage_key": "ai/barn-a/s6"},  # never uploaded
    ])
    db.ai_workflows.insert_many([
        {"_id": "wf1", "id": "wf1", "barn_id": "barn-a", "user_id": "u-groom", "created_at": BEFORE,
         "sources": [{"id": "slot1", "source_type": "voice_transcript"}], "units": [{"id": "u1", "fields": {"name": RAW}}]},
        {"_id": "wf2", "id": "wf2", "barn_id": "barn-a", "user_id": "u-groom", "created_at": BEFORE,
         "sources": [{"id": "slot2", "source_type": "voice_transcript"}], "units": []},
        {"_id": "wf3", "id": "wf3", "barn_id": "barn-a", "user_id": "u-groom", "created_at": BEFORE,
         "sources": [{"id": "slot3", "source_type": "invoice"}], "units": [{"id": "u3", "fields": {"name": RAW}}]},
    ])
    db.ai_workflow_commands.insert_many([
        {"_id": "c1", "workflow_id": "wf1", "barn_id": "barn-a", "action": "generate", "created_at": BEFORE,
         "draft_body": {"source_type": "voice_transcript", "source_text": RAW, "prompt": "Mia asked"}},
        {"_id": "c2", "workflow_id": "wf3", "barn_id": "barn-a", "action": "generate", "created_at": BEFORE,
         "draft_body": {"source_type": "invoice", "source_text": RAW}},
        {"_id": "c3", "workflow_id": "wf1", "barn_id": "barn-a", "action": "confirm", "created_at": BEFORE,
         "outcomes": [{"unit_id": "u1", "state": "completed",
                       "receipt": {"saved_record": {"id": "i9", "collection": "inventory", "name": RAW}}}],
         "reviewer_note": "Checked with Mia Lowe"},
        {"_id": "c4", "workflow_id": "wf1", "barn_id": "barn-a", "action": "generate", "created_at": BEFORE,
         "draft_body": {"source_type": "voice_transcript", "source_id": "s2", "source_text": None, "prompt": None}},
        {"_id": "c5", "workflow_id": "wf1", "barn_id": "barn-a", "action": "review_units", "created_at": BEFORE},  # keeps no text
        {"_id": "c6", "workflow_id": "wf3", "barn_id": "barn-a", "action": "confirm", "created_at": BEFORE,
         "reviewer_note": "Invoice checked with Mia"},  # a raw note on another source type still counts
        {"_id": "c7", "workflow_id": "wf3", "barn_id": "barn-a", "action": "confirm", "created_at": BEFORE, "reviewer_note": "  "},
        {"_id": "c8", "workflow_id": "wf3", "barn_id": "barn-a", "action": "confirm", "created_at": AFTER,
         "reviewer_note_metadata": {"reviewer_note_present": True}},  # since #862: hash only
        # A cancel after the cutoff copies a saved unit's receipt; the workflow began before it, so counted before.
        {"_id": "c9", "workflow_id": "wf1", "barn_id": "barn-a", "action": "cancel", "created_at": AFTER,
         "outcomes": [{"unit_id": "u1", "state": "completed",
                       "receipt": {"saved_record": {"id": "i9", "collection": "inventory", "name": RAW}}}]},
        {"_id": "c10", "workflow_id": "wf1", "barn_id": "barn-a", "action": "confirm", "created_at": BEFORE,
         "outcomes": [{"unit_id": "u1", "state": "failed", "error_code": "stale"}]},  # saved nothing: keeps no name
    ])
    db.horse_daily_check_logs.insert_many([
        {"id": "d1", "barn_id": "barn-a", "created_at": BEFORE, "notes": RAW,
         "ai_care_review": {"kind": "observation", "source_job_id": "j1"}},
        {"id": "d2", "barn_id": "barn-a", "created_at": BETWEEN, "notes": "the rider fed",
         "ai_care_review": {"kind": "feed_completed", "source_job_id": "j3"}},
        {"id": "d3", "barn_id": "barn-a", "created_at": BEFORE, "notes": "walk",
         "ai_care_review": {"kind": "barn_walk_observation", "source_job_id": "jw"}},
        {"id": "d4", "barn_id": "barn-a", "created_at": BEFORE, "notes": "typed by hand"},
    ])


def test_counts_each_kind_of_record_per_barn_on_each_side_of_its_cutoff(mongo_db):
    seed(mongo_db)
    result = counter.count(mongo_db, CUTOFF, CARE_CUTOFF)
    a, b = result["barns"]["barn-a"], result["barns"]["barn-b"]
    assert a == {"jobs": 2, "jobs_after": 1, "jobs_with_draft_output": 1, "jobs_with_save_receipt": 1, "jobs_removed": 1,
                 "saved_records": 1, "saved_records_after": 1,
                 "inline_sources": 1, "uploaded_files": 1, "sources_without_text": 2,
                 "workflow_generate_commands": 1, "workflows_with_output": 1, "workflow_outcome_commands": 2,
                 "care_handoff_checks": 1, "care_handoff_checks_after": 1, "reviewer_notes_raw": 2}
    assert b == {"jobs": 1, "jobs_removed": 1, "jobs_undated": 1, "inline_sources_after": 1}
    assert result["totals"]["jobs"] == 3 and result["totals"]["jobs_undated"] == 1
    assert result["cutoff"] == CUTOFF.isoformat() and result["care_cutoff"] == CARE_CUTOFF.isoformat()


def test_the_output_holds_barn_ids_and_counts_only(mongo_db):
    seed(mongo_db)
    text = json.dumps(counter.count(mongo_db, CUTOFF, CARE_CUTOFF))
    for leaked in ("Mia", "rider", "u-groom", "u-mgr", "j1", "s2", "c1", "wf1", "d1", "i1", "t1", "ai/barn-a", "sealed"):
        assert leaked not in text


class Recording:
    """The database as the script sees it, recording every pipeline and option it sends."""

    def __init__(self, db):
        self.db, self.calls = db, []

    def __getitem__(self, name):
        recorder = self

        class Collection:
            def aggregate(self, pipeline, **options):
                rows = list(recorder.db[name].aggregate(pipeline, **options))
                recorder.calls.append((name, pipeline, options, rows))
                return iter(rows)

            def __getattr__(self, attr):  # the script reads with aggregate only; anything else is a failure here
                raise AssertionError(f"unexpected {name}.{attr}")
        return Collection()


def test_no_text_field_ever_leaves_the_database_and_every_read_is_bounded(mongo_db):
    seed(mongo_db)
    recording = Recording(mongo_db)
    counter.count(recording, CUTOFF, CARE_CUTOFF)
    assert len(recording.calls) == 9
    for name, pipeline, options, rows in recording.calls:
        assert options.get("maxTimeMS") == counter.MAX_TIME_MS
        assert [next(iter(stage)) for stage in pipeline] == ["$match", "$project"]
        plain = {k for k, v in pipeline[1]["$project"].items() if v in (0, 1)}
        ids = {"barn_id", "created_at", "id", "source_draft_job_id", "workflow_id"}
        assert plain <= {"_id"} | ids, (name, plain)
        for row in rows:  # what actually came back: identifiers and timestamps, every computed field a boolean
            for key, value in row.items():
                assert key in ids or isinstance(value, bool), (name, key)
    assert sum(len(rows) for *_, rows in recording.calls) > 0


def test_main_prints_the_counts_as_json(mongo_db, mongo_url, monkeypatch, capsys):
    seed(mongo_db)
    monkeypatch.setenv("MONGO_URL", mongo_url)
    monkeypatch.setenv("DB_NAME", mongo_db.name)
    assert counter.main(["--cutoff", "2026-11-02T18:00:00Z", "--care-cutoff", "2026-11-01T12:00:00Z"]) == 0
    printed = capsys.readouterr()
    assert json.loads(printed.out)["totals"]["jobs"] == 3 and printed.err == ""


def test_a_malformed_url_reports_only_the_error_type(monkeypatch, capsys):
    """A password with an unescaped "/" makes the URL parser quote what follows it: never printed."""
    monkeypatch.setenv("MONGO_URL", f"mongodb://ES_Admin:{SECRET}@db.example.invalid/")
    monkeypatch.setenv("DB_NAME", "equinesync")
    assert counter.main(["--cutoff", "2026-11-02T18:00:00Z", "--care-cutoff", "2026-11-01T12:00:00Z"]) == 1
    printed = capsys.readouterr()
    assert printed.out == "" and printed.err.startswith("Count failed: ")
    for fragment in ("etPw", "ES_Admin", "example.invalid"):
        assert fragment not in printed.err


def test_a_bad_url_option_is_never_echoed_in_a_warning(monkeypatch, capsys, recwarn):
    import intake_recovery_raw_drafts_count as recovery_counter
    monkeypatch.setenv("MONGO_URL", "mongodb://db.example.invalid/?readPreference=TopSecretPref")
    monkeypatch.setenv("DB_NAME", "equinesync")
    counter.main(["--cutoff", "2026-11-02T18:00:00Z", "--care-cutoff", "2026-11-01T12:00:00Z"])
    asyncio.run(recovery_counter.main())
    printed = capsys.readouterr()
    assert "TopSecretPref" not in printed.out + printed.err
    assert not any("TopSecretPref" in str(w.message) for w in recwarn)


def test_the_recovery_count_reports_a_malformed_url_by_type_only(monkeypatch, capsys):
    import intake_recovery_raw_drafts_count as recovery_counter
    monkeypatch.setenv("MONGO_URL", f"mongodb://ES_Admin:{SECRET}@db.example.invalid/")
    monkeypatch.setenv("DB_NAME", "equinesync")
    assert asyncio.run(recovery_counter.main()) == 1
    printed = capsys.readouterr()
    assert printed.out == "" and printed.err.startswith("Count failed: ")
    for fragment in ("etPw", "ES_Admin", "example.invalid"):
        assert fragment not in printed.err


SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"


@pytest.mark.parametrize("script, args", [
    ("legacy_voice_transcript_count.py", ["--cutoff", "2026-11-02T18:00:00Z", "--care-cutoff", "2026-11-01T12:00:00Z"]),
    ("intake_recovery_raw_drafts_count.py", []),
])
@pytest.mark.parametrize("url", [f"mongodb://ES_Admin:{SECRET}@db.example.invalid/",
                                 "mongodb://db.example.invalid/?readPreference=TopSecretPref"])
def test_run_as_the_founder_runs_it_a_bad_url_prints_only_the_error_type(script, args, url):
    """A fresh interpreter, as the founder runs it: nothing the app imports has already read a good URL."""
    env = {k: v for k, v in os.environ.items() if not k.startswith(("MONGO", "DB_NAME"))}
    env.update(MONGO_URL=url, DB_NAME="equinesync", PYTHONWARNINGS="default")
    run = subprocess.run([sys.executable, str(SCRIPTS / script), *args], capture_output=True, text=True, timeout=120,
                         cwd=str(SCRIPTS.parent), env=env)
    assert run.returncode == 1 and run.stdout == ""
    assert run.stderr.strip().startswith("Count failed: ") and len(run.stderr.strip().splitlines()) == 1, run.stderr[-300:]
    for fragment in ("etPw", "ES_Admin", "example.invalid", "TopSecretPref"):
        assert fragment not in run.stderr


@pytest.mark.parametrize("value", ["2026-11-02T18:00:00", "2026-11-02", "yesterday"])
def test_a_cutoff_without_a_zone_is_refused(value):
    with pytest.raises(argparse.ArgumentTypeError):
        counter.parse_cutoff(value)


def test_a_zoned_cutoff_is_read_exactly():
    assert counter.parse_cutoff("2026-11-02T12:00:00-06:00") == CUTOFF


def test_main_needs_the_database_settings(monkeypatch, capsys):
    monkeypatch.delenv("MONGO_URL", raising=False)
    monkeypatch.delenv("DB_NAME", raising=False)
    assert counter.main(["--cutoff", "2026-11-02T18:00:00Z", "--care-cutoff", "2026-11-01T12:00:00Z"]) == 2
    assert "Set MONGO_URL and DB_NAME" in capsys.readouterr().err
