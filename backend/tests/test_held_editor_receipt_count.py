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
    receipt("pending"),                                            # half an hour
    receipt("pending", started="2026-11-07T02:00:00+00:00"),       # ten hours
    receipt("pending", started="2026-11-01T00:00:00Z"),            # six days, with a Z
    receipt("pending", started="2026-11-07T11:59:00"),             # a minute, no zone: read as UTC, may still run
    receipt("pending", started="2026-11-07T11:55:00+00:00"),       # exactly five minutes
    receipt("pending", started="2026-11-06T12:00:00+00:00"),       # exactly a day
    receipt("pending", started="2026-11-07T13:00:00+00:00"),       # an hour ahead: clock skew
    receipt("pending", started=None),
    receipt("pending", started="yesterday"),
    receipt("pending", page="equipment", started="2026-11-01T00:00:00+00:00"),
    receipt("rejected", rejection_code="module_action_not_applied"),
    receipt("completed"),
    receipt("claimed"),
    receipt("withdrawn", started=None, rejection_code="withdrawn_before_claim"),   # closed before it was ever claimed
    receipt("rejected", rejection_code="lesson_completion_not_applied", adapter="lesson_completion", action="complete"),
    receipt("rejected", rejection_code="command_not_applied", adapter="admin_facility_editor", action="save"),
    receipt("rejected", rejection_code="Bad Code! secret", adapter="admin_facility_editor", action="save"),
    receipt("rejected", rejection_code="secret_code", adapter="admin_facility_editor", action="save"),
    receipt("pending", adapter="admin_facility_editor", action="edit", started="2026-11-01T00:00:00+00:00"),  # recovers
    receipt("pending", adapter="care_editor_profile", action="save", started="2026-11-01T00:00:00+00:00"),  # can't
    receipt("pending", adapter="workspace_invite_action", action="resend", page="barn-a", started="2026-11-05T00:00:00+00:00"),
    {"state": "pending"},                                          # nothing else on it
]


@pytest.fixture
def db(isolated_app_database):
    isolated_app_database[counter.COLLECTION].insert_many([dict(row) for row in ROWS])
    return isolated_app_database


def test_each_receipt_counts_once_and_pending_ones_by_age(db):
    result = counter.count(db, now=NOW)
    rows = result["by_barn_adapter_action"]
    assert rows["barn-a / workspace_module / update"] == {
        "receipts": 14, "pending_under_5m": 1, "pending_5m_to_1d": 3, "pending_1d_or_more": 3, "pending_future": 1,
        "pending_no_time": 2, "released": 1, "rejected_other": 0, "withdrawn": 1, "completed": 1, "other_state": 1,
        "can_recover": False, "rejected_codes": {}}
    assert rows["barn-a / lesson_completion / complete"]["rejected_codes"] == {"lesson_completion_not_applied": 1}
    assert rows["barn-a / admin_facility_editor / save"]["rejected_codes"] == {"command_not_applied": 1, "other": 2}
    assert rows["barn-a / admin_facility_editor / edit"]["can_recover"] is True
    assert rows["barn-a / care_editor_profile / save"]["can_recover"] is False
    assert rows["barn-a / workspace_invite_action / resend"]["can_recover"] is False
    assert rows["unknown / unknown / unknown"]["pending_no_time"] == 1
    for counts in rows.values():
        assert sum(counts[key] for key in counter.COUNTS if key != "receipts") == counts["receipts"]
    assert result["totals"]["receipts"] == len(ROWS)


def test_only_adapters_without_recovery_count_as_held_for_good_and_not_while_still_running(db):
    # Nine module actions (all but the one a minute old), the invitation and the Care profile; never the facility edit.
    assert counter.count(db, now=NOW)["totals"]["held_for_good"] == 11


def test_a_withdrawn_action_is_never_counted_as_held(isolated_app_database):
    rows = isolated_app_database[counter.COLLECTION]
    rows.insert_many([receipt("withdrawn", started=started, rejection_code="withdrawn_before_claim")
                      for started in (None, "2026-11-01T00:00:00+00:00")])
    result = counter.count(isolated_app_database, now=NOW)
    assert result["totals"]["held_for_good"] == 0 and result["totals"]["withdrawn"] == 2
    assert sum(result["totals"][key] for key in counter.PENDING) == 0 and result["by_page"] == {}


def test_a_barn_id_containing_the_separator_still_counts_under_its_own_adapter(isolated_app_database):
    isolated_app_database[counter.COLLECTION].insert_one(receipt("pending", barn="a / b", started="2026-11-01T00:00:00Z"))
    result = counter.count(isolated_app_database, now=NOW)
    assert result["by_barn_adapter_action"]["a / b / workspace_module / update"]["can_recover"] is False
    assert result["totals"]["held_for_good"] == 1


def _recovery_hooks(endpoint):
    """The recovery callbacks register_editor_command closed over for one mounted command route."""
    import types
    found, seen, wanted = {}, set(), ("reconcile", "not_applied", "protected_receipt_handler", "receipt_handler", "adapter")
    def walk(fn):
        if id(fn) in seen or not isinstance(fn, types.FunctionType):
            return
        seen.add(id(fn))
        for name, cell in zip(fn.__code__.co_freevars, fn.__closure__ or ()):
            try:
                value = cell.cell_contents
            except ValueError:
                continue
            if name in wanted and name not in found:
                found[name] = value
            if isinstance(value, types.FunctionType) and value.__module__ == "core.editor_commands":
                walk(value)
    walk(endpoint)
    return found


def test_no_recovery_matches_every_editor_command_the_app_mounts(client):
    import server
    adapters = {}
    def walk(routes):
        for route in routes:
            if (getattr(route, "name", "") or "").startswith("editor_command_"):
                hooks = _recovery_hooks(route.endpoint)
                recovers = any(hooks.get(k) is not None for k in ("reconcile", "not_applied", "protected_receipt_handler", "receipt_handler"))
                adapters.setdefault(hooks["adapter"], set()).add(recovers)
            walk(getattr(route, "routes", None) or [])
    walk(server.app.routes)
    assert len(adapters) > 40  # the walk found the registrations
    assert not [a for a, kinds in adapters.items() if len(kinds) > 1]  # no adapter mixes the two
    assert {a for a, kinds in adapters.items() if kinds == {False}} == counter.NO_RECOVERY


def test_held_module_actions_are_shown_by_page(db):
    pages = counter.count(db, now=NOW)["by_page"]
    assert pages["barn-a / arena-schedule"] == {"pending_under_5m": 1, "pending_5m_to_1d": 3, "pending_1d_or_more": 2,
                                                "pending_future": 1, "pending_no_time": 2}
    assert pages["barn-a / equipment"]["pending_1d_or_more"] == 1
    assert set(pages) == {"barn-a / arena-schedule", "barn-a / equipment"}  # invitations and lessons aren't pages here


def test_the_output_is_names_and_counts_only(db):
    text = json.dumps(counter.count(db, now=NOW))
    assert "secret" not in text and "2026-" not in text


def test_the_projection_reads_only_what_is_counted():
    assert set(counter.PROJECTION) == {"_id", "barn_id", "adapter", "action", "state", "rejection_code", "started_at",
                                       "context.subject_id"}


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


@pytest.mark.parametrize("url", ["not a url", "mongodb://secret-user:secret-pass@127.0.0.1:1/?bad=option",
                                 "mongodb://127.0.0.1:1/?readPreference=secret-pref"])  # its warning quotes the value
def test_a_failure_never_echoes_the_connection_string(url):
    env = {**os.environ, "MONGO_URL": url, "DB_NAME": "x"}
    done = subprocess.run([sys.executable, "-I", str(SCRIPT)], env=env, capture_output=True, text=True, timeout=60)
    assert done.returncode == 1
    assert "secret" not in done.stderr + done.stdout and "not a url" not in done.stderr + done.stdout
