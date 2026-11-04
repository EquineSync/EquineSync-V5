"""The founder's read-only count of barns that may be on the New York default."""
from __future__ import annotations

import ast
from pathlib import Path

from scripts.barn_zone_inventory import summarize

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "barn_zone_inventory.py"


def test_barns_are_sorted_by_what_their_zone_can_tell_us():
    barns = [{"id": "none"}, {"id": "empty", "timezone": ""}, {"id": "self", "timezone": "America/New_York", "source": "self_serve_signup"},
             {"id": "other", "timezone": "America/New_York"}, {"id": "denver", "timezone": "America/Denver"},
             {"id": "denver2", "timezone": "America/Denver"}, {"id": "self_real", "timezone": "America/Chicago", "source": "self_serve_signup"}]
    out = summarize(barns, [])
    assert out["barns"] == 7 and out["no_zone_stored"] == ["empty", "none"]
    assert out["new_york_self_serve"] == ["self"] and out["new_york_other"] == ["other"]
    assert out["zones"] == {"America/Denver": 2, "America/Chicago": 1}


def test_a_legacy_zone_is_read_as_the_app_reads_it():
    barns = [{"id": "moved", "timezone": "America/Denver", "profile_in_barns": True}, {"id": "old_wins", "timezone": "America/New_York"}, {"id": "old_blank"}]
    legacy = [{"id": "moved", "timezone": "America/Chicago"}, {"id": "old_wins", "timezone": "America/Chicago"}, {"id": "old_blank"}, {"id": "legacy_only"}]
    out = summarize(barns, legacy)
    assert out["zones"] == {"America/Denver": 1, "America/Chicago": 1}
    assert out["no_zone_stored"] == ["legacy_only", "old_blank"] and out["barns"] == 4


def test_it_only_reads():
    on_collections = {node.func.attr for node in ast.walk(ast.parse(SCRIPT.read_text()))
                      if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and isinstance(node.func.value, ast.Attribute)
                      and isinstance(node.func.value.value, ast.Name) and node.func.value.value.id == "db"}
    assert on_collections == {"find"}
