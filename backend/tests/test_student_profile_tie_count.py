"""backend/scripts/student_profile_tie_count.py: the lead's read-only count, for staging first, of stored ties to a
student profile that the #1736 check would now refuse (issue #1736, step 3)."""
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "student_profile_tie_count.py"
sys.path.insert(0, str(SCRIPT.parent))


def load():
    assert SCRIPT.exists(), "no count script"   # in the test body, so its absence fails the test rather than its setup
    import importlib
    return importlib.import_module("student_profile_tie_count")


class Rows:
    def __init__(self, rows):
        self.rows = rows

    def find(self, query, projection):
        assert query == {} and projection.get("_id") == 0
        return [{key: row[key] for key in projection if key in row} for row in self.rows]


class Db:
    student_profiles = Rows([
        {"id": "s-a", "barn_id": "barn-a"},
        {"id": "s-b", "barn_id": "barn-b"},
        {"id": "s-deleted", "barn_id": "barn-a", "deleted_at": "2026-11-01"},
        {"id": "s-archived", "barn_id": "barn-a", "archived_at": "2026-11-01"},
        {"id": "s-inactive", "barn_id": "barn-a", "status": " Inactive "},
        {"id": "s-status-ok", "barn_id": "barn-a", "status": "active"},
        {"barn_id": "barn-a"},
    ])
    riders = Rows([
        {"barn_id": "barn-a", "student_profile_id": "s-a"},
        {"barn_id": "barn-a", "student_profile_id": "s-status-ok"},
        {"barn_id": "barn-a", "student_profile_id": "s-b"},
        {"barn_id": "barn-a", "student_profile_id": "s-gone"},
        {"barn_id": "barn-a", "student_profile_id": "s-deleted"},
        {"barn_id": "barn-a", "student_profile_id": "s-archived"},
        {"barn_id": "barn-a", "student_profile_id": "s-inactive"},
        {"barn_id": "barn-a", "student_profile_id": ["s-a"]},
        {"barn_id": "barn-a", "student_profile_id": ""},
        {"barn_id": "barn-a", "student_profile_id": None},
        {"barn_id": "barn-a"},
        {"student_profile_id": "s-a"},
    ])
    lessons = Rows([
        {"barn_id": "barn-b", "student_profile_id": "s-b"},
        {"barn_id": "barn-b", "student_profile_id": "s-a"},
        {"barn_id": "barn-b", "student_profile_id": "s-gone"},
        {"barn_id": "barn-b"},
    ])


def test_each_tie_counts_once_and_the_totals_add_up():
    counter = load()
    result = counter.count(Db)
    riders = result["barns"]["barn-a"]["riders"]
    assert riders == {"tied": 8, "stands": 2, "profile_missing": 1, "profile_other_barn": 1, "profile_ended": 3,
                      "malformed": 1}
    assert sum(riders[key] for key in counter.OUTCOMES) == riders["tied"]
    assert result["barns"]["unknown"]["riders"]["profile_other_barn"] == 1   # a row naming no barn is in no profile's barn
    lessons = result["barns"]["barn-b"]["lessons"]
    assert lessons == {"tied": 3, "stands": 1, "profile_missing": 1, "profile_other_barn": 1, "profile_ended": 0,
                       "malformed": 0}
    assert result["totals"]["riders"]["tied"] == 9 and result["totals"]["lessons"]["tied"] == 3
    assert result["barns"]["barn-a"]["lessons"]["tied"] == 0


def test_it_reads_an_ended_profile_as_the_app_does():
    counter = load()
    from core import rider_access
    assert set(counter.ENDED_STATUSES) == set(rider_access._ENDED_PROFILE)   # a copy: the script imports no app code
    for row in ({"deleted_at": "x"}, {"archived_at": "x"}, *({"status": s} for s in rider_access._ENDED_PROFILE),
                {"status": "active"}, {}):
        assert counter.ended(row) is (not rider_access.is_live_record(row)), row


def test_the_output_is_barn_ids_and_counts_only():
    counter = load()
    text = json.dumps(counter.count(Db))
    for value in ("s-a", "s-b", "s-gone", "s-deleted"):
        assert value not in text


def test_the_script_writes_nothing_and_imports_no_app_code():
    assert SCRIPT.exists(), "no count script"
    source = SCRIPT.read_text()
    code = source.split('"""', 2)[2]
    assert not re.search(r"\.(insert|update|delete|replace|bulk_write|drop|find_one_and|rename|create_index)", code)
    assert not re.search(r"^\s*(from|import)\s+(core|routes|server|services)\b", code, re.M)
    assert "--apply" not in source


def test_it_runs_isolated_and_refuses_without_its_settings():
    assert SCRIPT.exists(), "no count script"
    env = {key: value for key, value in os.environ.items() if key not in ("MONGO_URL", "DB_NAME")}
    done = subprocess.run([sys.executable, "-I", str(SCRIPT)], env=env, capture_output=True, text=True, timeout=60)
    assert done.returncode == 2
    assert "Set MONGO_URL and DB_NAME" in done.stderr


@pytest.mark.parametrize("url", ["not a url", "mongodb://secret-user:secret-pass@127.0.0.1:1/?bad=option"])
def test_a_failure_never_echoes_the_connection_string(url):
    assert SCRIPT.exists(), "no count script"
    env = {**os.environ, "MONGO_URL": url, "DB_NAME": "x"}
    done = subprocess.run([sys.executable, "-I", str(SCRIPT)], env=env, capture_output=True, text=True, timeout=60)
    assert done.returncode == 1
    assert "secret" not in done.stderr + done.stdout and "not a url" not in done.stderr + done.stdout
