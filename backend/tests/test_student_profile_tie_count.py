"""backend/scripts/student_profile_tie_count.py: the lead's read-only count, for staging first, of stored student
profile ids on rider records and lessons: by whether each names a current profile in its row's barn, and by who made
each row (issue #1736, step 3)."""
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "student_profile_tie_count.py"
# A prefix match: ".insert" must also catch insert_one and insert_many (review 2 of #1736: a trailing \b missed them).
# It reads the source, so a call made through getattr is not seen: the lead's read-only connection is what stops a write.
WRITES = re.compile(r"\.(insert|update|delete|replace|bulk_write|drop|find_one_and|rename|create_index|create_collection"
                    r"|create_search_index|command|cursor_command|aggregate)|\$out\b|\$merge\b|\bgridfs\b|\bencryption\b")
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
    users = Rows([
        {"id": "u-mgr", "barn_id": "barn-a", "role": " Barn_Manager "},   # read as the app reads a role: trimmed, any case
        {"id": "u-tr", "barn_id": "barn-a", "role": " Trainer "},
        {"id": "u-far", "barn_id": "barn-b", "role": "barn_owner"},
        {"id": "u-nobarn", "role": "admin"},
        # Deleted in the app: core/account_lifecycle keeps the record, its role and its barn (a tombstone).
        {"id": "u-deleted", "barn_id": "barn-a", "role": "trainer", "account_status": "deleted", "deleted_at": "2026-11-01"},
        {"barn_id": "barn-a", "role": "admin"},
    ])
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
        {"barn_id": "barn-a", "student_profile_id": "s-a", "created_by": "u-mgr"},
        {"barn_id": "barn-a", "student_profile_id": "s-status-ok", "created_by": "u-tr"},
        {"barn_id": "barn-a", "student_profile_id": "s-b", "created_by": "u-far"},
        {"barn_id": "barn-a", "student_profile_id": "s-gone"},
        {"barn_id": "barn-a", "student_profile_id": "s-deleted", "created_by": "u-gone"},
        {"barn_id": "barn-a", "student_profile_id": "s-archived", "created_by": "u-mgr"},
        {"barn_id": "barn-a", "student_profile_id": "s-inactive", "created_by": ""},
        {"barn_id": "barn-a", "student_profile_id": ["s-a"], "created_by": "u-tr"},
        {"barn_id": "barn-a", "student_profile_id": "", "created_by": "u-tr"},
        {"barn_id": "barn-a", "student_profile_id": None, "created_by": "u-tr"},
        {"barn_id": "barn-a", "created_by": "u-tr"},
        {"barn_id": "barn-a", "student_profile_id": "s-a", "created_by": "u-far"},            # stands; made by one at home elsewhere
        {"barn_id": "barn-a", "student_profile_id": "s-status-ok"},                           # stands; no maker recorded
        {"barn_id": "barn-a", "student_profile_id": "   ", "created_by": "u-tr"},             # only spaces: readers keep it as an id
        {"barn_id": "barn-a", "student_profile_id": " s-a ", "created_by": "u-mgr"},  # padded: readers match ids exactly
        {"barn_id": "barn-a", "student_profile_id": "s-gone", "created_by": "u-deleted"},     # a maker deleted in the app
        {"barn_id": "barn-a", "student_profile_id": [], "created_by": "u-mgr"},               # falsy, but not None or ""
        {"student_profile_id": "s-a", "created_by": "u-nobarn"},
        {"barn_id": "primary", "student_profile_id": "s-gone", "created_by": "u-nobarn"},
    ])
    lessons = Rows([
        {"barn_id": "barn-b", "student_profile_id": "s-b", "created_by_user_id": "u-far"},
        {"barn_id": "barn-b", "student_profile_id": "s-a", "created_by_user_id": "u-tr"},
        {"barn_id": "barn-b", "student_profile_id": "s-gone", "created_by": "u-far"},   # a lesson's maker field is created_by_user_id
        {"barn_id": "barn-b", "created_by_user_id": "u-far"},
    ])


def test_each_tie_counts_once_and_the_totals_add_up():
    counter = load()
    result = counter.count(Db)
    riders = result["barns"]["barn-a"]["riders"]
    assert riders == {"tied": 14, "stands": 4, "profile_missing": 2, "profile_other_barn": 1, "profile_ended": 3,
                      "malformed": 4, "maker_management_now": 4, "maker_other_now": 4, "maker_not_home_here": 3,
                      "maker_not_recorded": 3, "stands_maker_other_now": 1, "stands_maker_not_home_here": 1,
                      "stands_maker_not_recorded": 1}
    assert sum(riders[key] for key in counter.OUTCOMES) == riders["tied"]
    assert sum(riders[key] for key in counter.MAKER_OUTCOMES) == riders["tied"]
    assert result["barns"]["unknown"]["riders"]["maker_not_home_here"] == 1   # no barn on the row: nobody's home here
    assert result["barns"]["primary"]["riders"]["maker_management_now"] == 1  # a person with no barn is at home in primary
    assert result["barns"]["unknown"]["riders"]["profile_other_barn"] == 1   # a row naming no barn is in no profile's barn
    lessons = result["barns"]["barn-b"]["lessons"]
    assert lessons == {"tied": 3, "stands": 1, "profile_missing": 1, "profile_other_barn": 1, "profile_ended": 0,
                       "malformed": 0, "maker_management_now": 1, "maker_other_now": 0, "maker_not_home_here": 1,
                       "maker_not_recorded": 1, "stands_maker_other_now": 0, "stands_maker_not_home_here": 0,
                       "stands_maker_not_recorded": 0}
    assert result["totals"]["riders"]["tied"] == 16 and result["totals"]["lessons"]["tied"] == 3
    # On top of the two partitions: the rows whose profile stands, by their maker when that maker is not management now.
    # Each of the three is pinned by its own row in barn-a (a trainer at home here; one at home elsewhere; none recorded).
    stands = {k: riders[k] for k in counter.STANDS_BY_MAKER}
    assert stands == {"stands_maker_other_now": 1, "stands_maker_not_home_here": 1, "stands_maker_not_recorded": 1}
    assert result["barns"]["barn-a"]["lessons"]["tied"] == 0


def test_it_reads_an_ended_profile_as_the_app_does():
    counter = load()
    from core import rider_access
    assert set(counter.ENDED_STATUSES) == set(rider_access._ENDED_PROFILE)   # a copy: the script imports no app code
    for row in ({"deleted_at": "x"}, {"archived_at": "x"}, *({"status": s} for s in rider_access._ENDED_PROFILE),
                {"status": "active"}, {}):
        assert counter.ended(row) is (not rider_access.is_live_record(row)), row


def test_it_reads_management_and_a_home_barn_as_the_app_does():
    counter = load()
    from core import barn_scope, tenancy
    assert hasattr(counter, "MANAGEMENT_ROLES") and hasattr(counter, "HOME_BARN_WHEN_UNSET"), "the count reads no maker"
    assert set(counter.MANAGEMENT_ROLES) == set(barn_scope.BARN_MANAGEMENT_ROLES)
    assert counter.HOME_BARN_WHEN_UNSET == tenancy.resolve_barn_id({})


def test_the_output_is_barn_ids_and_counts_only():
    counter = load()
    text = json.dumps(counter.count(Db))
    for value in ("s-a", "s-b", "s-gone", "s-deleted", "u-mgr", "u-tr", "u-far", "u-nobarn"):
        assert value not in text


def test_the_script_writes_nothing_and_imports_no_app_code():
    assert SCRIPT.exists(), "no count script"
    source = SCRIPT.read_text()
    code = source.split('"""', 2)[2]
    assert not WRITES.search(code)
    assert not re.search(r"^\s*(from|import)\s+(core|routes|server|services)\b", code, re.M)
    assert "--apply" not in source


@pytest.mark.parametrize("call", ["db.riders.insert_one(", ".insert_many(", ".update_one(", ".update_many(", ".delete_one(",
                                  ".replace_one(", ".find_one_and_update(", ".drop_collection(", ".drop_database(",
                                  ".create_indexes(", ".bulk_write(", ".command(", ".aggregate(", '"$merge"', '"$out"',
                                  ".rename(", ".create_collection(", ".cursor_command(", ".create_search_index(",
                                  "import gridfs", "from pymongo.encryption import ClientEncryption"])
def test_the_write_guard_sees_the_write_calls(call):
    assert WRITES.search(call), call


def test_the_write_guard_lets_a_read_through():
    assert not WRITES.search('db.riders.find({}, {"_id": 0})')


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
