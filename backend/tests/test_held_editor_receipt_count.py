"""backend/scripts/held_editor_receipt_count.py: the founder's read-only count of editor actions held for good."""
import json
import os
import re
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "held_editor_receipt_count.py"
sys.path.insert(0, str(SCRIPT.parent))
import held_editor_receipt_count as counter  # noqa: E402

NOW = datetime(2026, 11, 7, 12, 0, tzinfo=timezone.utc)


def receipt(state, started="2026-11-07T11:30:00+00:00", adapter="workspace_module", action="update", page="arena-schedule",
            barn="barn-a", **extra):
    return {"barn_id": barn, "adapter": adapter, "action": action, "state": state, "started_at": started,
            "request_id": "request-secret", "actor_id": "person-secret", "fingerprint": "fingerprint-secret",
            "context": {"subject_id": page, "record_id": "record-secret"}, "result": {"note": "content-secret"}, **extra}


ROWS = [
    receipt("pending"),                                            # half an hour: may still be running
    receipt("pending", started="2026-11-07T02:00:00+00:00"),       # ten hours
    receipt("pending", started="2026-11-01T00:00:00Z"),            # six days, with a Z
    receipt("pending", started="2026-11-07T11:59:00"),             # no zone: read as UTC
    receipt("pending", started=None),
    receipt("pending", started="yesterday"),
    receipt("pending", page="equipment", started="2026-11-01T00:00:00+00:00"),
    receipt("rejected", rejection_code="module_action_not_applied"),
    receipt("rejected", rejection_code="lesson_completion_not_applied", adapter="lesson_completion", action="complete"),
    receipt("completed"),
    receipt("claimed"),
    receipt("pending", adapter="workspace_invite_action", action="resend", page="barn-a", started="2026-11-05T00:00:00+00:00"),
    {"state": "pending"},                                          # nothing else on it
]


@pytest.fixture
def db(isolated_app_database):
    isolated_app_database[counter.COLLECTION].insert_many([dict(row) for row in ROWS])
    return isolated_app_database


def test_each_receipt_counts_once_and_held_ones_by_age(db):
    result = counter.count(db, now=NOW)
    module = result["by_barn_adapter_action"]["barn-a / workspace_module / update"]
    assert module == {"receipts": 10, "pending_under_1h": 2, "pending_1h_to_1d": 1, "pending_over_1d": 2,
                      "pending_no_time": 2, "released": 1, "rejected_other": 0, "completed": 1, "other_state": 1}
    assert result["by_barn_adapter_action"]["barn-a / lesson_completion / complete"]["rejected_other"] == 1
    assert result["by_barn_adapter_action"]["barn-a / workspace_invite_action / resend"]["pending_over_1d"] == 1
    assert result["by_barn_adapter_action"]["unknown / unknown / unknown"]["pending_no_time"] == 1
    for counts in result["by_barn_adapter_action"].values():
        assert sum(counts[key] for key in counter.COUNTS if key != "receipts") == counts["receipts"]
    assert result["totals"]["receipts"] == len(ROWS)


def test_held_module_actions_are_shown_by_page(db):
    pages = counter.count(db, now=NOW)["by_page"]
    assert pages["barn-a / arena-schedule"] == {"pending_under_1h": 2, "pending_1h_to_1d": 1, "pending_over_1d": 1,
                                                "pending_no_time": 2}
    assert pages["barn-a / equipment"]["pending_over_1d"] == 1
    assert set(pages) == {"barn-a / arena-schedule", "barn-a / equipment"}  # invitations and lessons aren't pages here


def test_the_output_is_names_and_counts_only(db):
    text = json.dumps(counter.count(db, now=NOW))
    assert "secret" not in text and "2026-" not in text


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
