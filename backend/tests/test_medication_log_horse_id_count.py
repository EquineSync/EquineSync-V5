"""backend/scripts/medication_log_horse_id_count.py: the founder's read-only count before any medication log backfill."""
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "medication_log_horse_id_count.py"
sys.path.insert(0, str(SCRIPT.parent))
import medication_log_horse_id_count as counter  # noqa: E402


class Rows:
    def __init__(self, rows):
        self.rows = rows

    def find(self, query, projection):
        assert query == {} and projection.get("_id") == 0
        return [{key: row[key] for key in projection if key in row} for row in self.rows]


class Db:
    horses = Rows([{"id": "h-a", "barn_id": "barn-a"}, {"id": "h-b", "barn_id": "barn-b"}, {"barn_id": "barn-a"},
                   {"id": "h-moved", "barn_id": "barn-b"},
                   {"id": "h-kept", "barn_id": "barn-c", "owner_id": "u-a"},
                   {"id": "h-same", "barn_id": "barn-c", "owner_id": "u-a", "merged_into_horse_id": "h-kept"},
                   {"id": "h-other", "barn_id": "barn-c", "owner_id": "u-b", "merged_into_horse_id": "h-kept"},
                   # The same person in another field, and a merged horse with no owner, aren't disputes.
                   {"id": "h-field", "barn_id": "barn-c", "primary_owner_id": "u-a", "merged_into_horse_id": "h-kept"},
                   {"id": "h-none", "barn_id": "barn-c", "merged_into_horse_id": "h-kept"},
                   # Different owners with no owner_id on either, a co-owner, and a malformed list.
                   {"id": "h-kept2", "barn_id": "barn-d", "primary_owner_id": "u-a"},
                   {"id": "h-primary", "barn_id": "barn-d", "primary_owner_id": "u-b", "merged_into_horse_id": "h-kept2"},
                   {"id": "h-co", "barn_id": "barn-d", "primary_owner_id": "u-a", "secondary_owner_ids": ["u-b"],
                    "merged_into_horse_id": "h-kept2"},
                   {"id": "h-bad", "barn_id": "barn-d", "owner_user_ids": "not-a-list", "owner_id": ["x"],
                    "merged_into_horse_id": "h-kept2"}])
    medications = Rows([
        {"id": "m-a", "barn_id": "barn-a", "horse_id": "h-a"},
        {"id": "m-b", "barn_id": "barn-b", "horse_id": "h-b"},
        {"id": "m-nohorse", "barn_id": "barn-a"},
        {"id": "m-gone", "barn_id": "barn-a", "horse_id": "h-gone"},
        {"id": "m-moved", "barn_id": "barn-a", "horse_id": "h-moved"},
        {"id": "m-unscoped", "horse_id": "h-a"},
    ])
    medication_logs = Rows([
        {"barn_id": "barn-a", "medication_id": "m-a"},
        {"barn_id": "barn-a", "medication_id": "m-a", "horse_id": None},
        {"barn_id": "barn-a", "medication_id": "m-a", "horse_id": "h-a"},
        {"barn_id": "barn-a", "medication_id": "m-a", "horse_id": "h-b"},
        {"barn_id": "barn-a", "medication_id": "m-deleted"},
        {"barn_id": "barn-a", "medication_id": "m-b"},
        {"barn_id": "barn-a", "medication_id": "m-nohorse"},
        {"barn_id": "barn-a", "medication_id": "m-gone"},
        {"barn_id": "barn-a", "medication_id": ["not", "an", "id"]},
        {"barn_id": "barn-a", "medication_id": "m-moved"},
        {"medication_id": "m-a"},
        {"medication_id": "m-unscoped"},
    ])


def test_each_log_counts_once_and_the_totals_add_up():
    result = counter.count(Db)
    barn = result["barns"]["barn-a"]
    assert barn == {"logs": 10, "already_stamped": 2, "would_stamp": 2, "medication_missing": 2,
                    "medication_other_barn": 1, "medication_no_horse": 1, "horse_missing": 1,
                    "horse_in_other_barn": 1, "stamp_disagrees": 1, "merges_across_owners": 0}
    assert sum(barn[key] for key in counter.OUTCOMES) == barn["logs"]
    assert result["barns"]["unknown"]["medication_other_barn"] == 2  # neither names a barn, so neither is the same one
    assert result["totals"]["logs"] == 12
    assert result["barns"]["barn-c"]["merges_across_owners"] == 1
    assert result["barns"]["barn-d"]["merges_across_owners"] == 2


def test_the_output_is_barn_ids_and_counts_only():
    text = json.dumps(counter.count(Db))
    for value in ("h-a", "h-b", "m-a", "h-gone", "u-a", "u-b"):
        assert value not in text


def test_the_script_writes_nothing_and_imports_no_app_code():
    source = SCRIPT.read_text()
    code = source.split('"""', 2)[2]
    assert not re.search(r"\.(insert|update|delete|replace|bulk_write|drop|find_one_and|rename|create_index)", code)
    assert not re.search(r"^\s*(from|import)\s+(core|routes|server|services)\b", code, re.M)
    assert "--apply" not in source


def test_it_runs_isolated_and_refuses_without_its_settings():
    env = {key: value for key, value in os.environ.items() if key not in ("MONGO_URL", "DB_NAME")}
    done = subprocess.run([sys.executable, "-I", str(SCRIPT)], env=env, capture_output=True, text=True, timeout=60)
    assert done.returncode == 2
    assert "Set MONGO_URL and DB_NAME" in done.stderr


@pytest.mark.parametrize("url", ["not a url", "mongodb://secret-user:secret-pass@127.0.0.1:1/?bad=option"])
def test_a_failure_never_echoes_the_connection_string(url):
    env = {**os.environ, "MONGO_URL": url, "DB_NAME": "x"}
    done = subprocess.run([sys.executable, "-I", str(SCRIPT)], env=env, capture_output=True, text=True, timeout=60)
    assert done.returncode == 1
    assert "secret" not in done.stderr + done.stdout and "not a url" not in done.stderr + done.stdout
