"""backend/scripts/legacy_voice_transcript_count.py: the founder's read-only count of voice-transcript records kept
before #852 withheld young riders' names at intake (AI group, 1 Nov 2026). Real Mongo, one database per test."""
import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import legacy_voice_transcript_count as counter  # noqa: E402

CUTOFF = datetime(2026, 11, 2, 18, 0, tzinfo=timezone.utc)
BEFORE, AFTER = "2026-10-20T09:00:00+00:00", "2026-11-03T09:00:00+00:00"
RAW = "Mia Lowe left the arena gate open"


def seed(db):
    db.ai_draft_jobs.insert_many([
        {"id": "j1", "barn_id": "barn-a", "user_id": "u-groom", "source_type": "voice_transcript", "created_at": BEFORE,
         "draft_result": {"items": [{"name": RAW}]}},
        {"id": "j2", "barn_id": "barn-a", "user_id": "u-groom", "source_type": "voice_transcript", "created_at": BEFORE,
         "draft_result": None, "deleted_at": "2026-10-21T00:00:00+00:00"},
        {"id": "j3", "barn_id": "barn-a", "user_id": "u-groom", "source_type": "voice_transcript", "created_at": AFTER},
        {"id": "j4", "barn_id": "barn-a", "user_id": "u-groom", "source_type": "invoice", "created_at": BEFORE,
         "draft_result": {"items": [{"name": RAW}]}},
        {"id": "j5", "barn_id": "barn-b", "user_id": "u-mgr", "source_type": "voice_transcript",
         "created_at": datetime(2026, 10, 1, tzinfo=timezone.utc).replace(tzinfo=None), "status": "discarded"},
        {"id": "j6", "barn_id": "barn-b", "user_id": "u-mgr", "source_type": "voice_transcript"},
    ])
    db.ai_draft_sources.insert_many([
        {"id": "s1", "barn_id": "barn-a", "source_type": "voice_transcript", "created_at": BEFORE, "storage_key": None,
         "inline_original": {"ciphertext": "sealed"}},
        {"id": "s2", "barn_id": "barn-a", "source_type": "voice_transcript", "created_at": BEFORE, "storage_key": "ai/barn-a/s2"},
        {"id": "s3", "barn_id": "barn-a", "source_type": "barn_walk", "created_at": BEFORE, "storage_key": None},
        {"id": "s4", "barn_id": "barn-b", "source_type": "voice_transcript", "created_at": AFTER, "storage_key": None},
    ])
    db.ai_workflow_commands.insert_many([
        {"_id": "c1", "barn_id": "barn-a", "action": "generate", "created_at": BEFORE,
         "draft_body": {"source_type": "voice_transcript", "source_text": RAW, "prompt": "Mia asked"}},
        {"_id": "c2", "barn_id": "barn-a", "action": "generate", "created_at": BEFORE,
         "draft_body": {"source_type": "invoice", "source_text": RAW}},
        {"_id": "c3", "barn_id": "barn-a", "action": "confirm", "created_at": BEFORE},
    ])


def test_counts_each_kind_of_record_per_barn_before_and_after_the_cutoff(mongo_db):
    seed(mongo_db)
    result = counter.count(mongo_db, CUTOFF)
    a, b = result["barns"]["barn-a"], result["barns"]["barn-b"]
    assert a == {"jobs": 2, "jobs_after": 1, "jobs_with_draft_output": 1, "jobs_removed": 1,
                 "inline_sources": 1, "uploaded_files": 1, "workflow_commands": 1}
    assert b == {"jobs": 1, "jobs_removed": 1, "jobs_undated": 1, "inline_sources_after": 1}  # a naive datetime reads as UTC
    assert result["totals"]["jobs"] == 3 and result["totals"]["jobs_undated"] == 1 and result["cutoff"] == CUTOFF.isoformat()


def test_the_output_holds_barn_ids_and_counts_only(mongo_db):
    seed(mongo_db)
    text = json.dumps(counter.count(mongo_db, CUTOFF))
    for leaked in ("Mia", "u-groom", "u-mgr", "j1", "s2", "c1", "ai/barn-a", "sealed"):
        assert leaked not in text


class Recording:
    """The database as the script sees it, recording every pipeline it sends."""

    def __init__(self, db):
        self.db, self.pipelines = db, []

    def __getitem__(self, name):
        recorder = self

        class Collection:
            def aggregate(self, pipeline):
                recorder.pipelines.append(pipeline)
                return recorder.db[name].aggregate(pipeline)

            def __getattr__(self, attr):  # the script reads with aggregate only; anything else is a failure here
                raise AssertionError(f"unexpected {name}.{attr}")
        return Collection()


def test_no_text_field_ever_leaves_the_database(mongo_db):
    seed(mongo_db)
    recording = Recording(mongo_db)
    counter.count(recording, CUTOFF)
    assert len(recording.pipelines) == 3
    for pipeline in recording.pipelines:
        project = next(stage["$project"] for stage in pipeline if "$project" in stage)
        plain = {k for k, v in project.items() if v in (0, 1)}
        assert plain <= {"_id", "barn_id", "created_at"}
        assert all(isinstance(v, dict) for k, v in project.items() if k not in plain)  # presence flags only
        assert "draft_body.source_text" not in json.dumps(pipeline) and "inline_original" not in json.dumps(pipeline)


@pytest.mark.parametrize("value", ["2026-11-02T18:00:00", "2026-11-02", "yesterday"])
def test_a_cutoff_without_a_zone_is_refused(value):
    with pytest.raises(argparse.ArgumentTypeError):
        counter.parse_cutoff(value)


def test_a_zoned_cutoff_is_read_exactly():
    assert counter.parse_cutoff("2026-11-02T12:00:00-06:00") == CUTOFF


def test_main_needs_the_database_settings(monkeypatch, capsys):
    monkeypatch.delenv("MONGO_URL", raising=False)
    monkeypatch.delenv("DB_NAME", raising=False)
    assert counter.main(["--cutoff", "2026-11-02T18:00:00Z"]) == 2
    assert "Set MONGO_URL and DB_NAME" in capsys.readouterr().err
