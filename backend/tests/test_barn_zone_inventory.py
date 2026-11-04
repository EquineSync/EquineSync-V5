"""The founder's read-only count of barns that may be on the New York default."""
from __future__ import annotations

import ast
import json
from pathlib import Path

from scripts.barn_zone_inventory import summarize

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "barn_zone_inventory.py"


def barn(barn_id, **extra):
    return {"id": barn_id, "name": f"Barn {barn_id}", **extra}


def ids(rows):
    return [row["id"] for row in rows]


def test_barns_are_sorted_by_what_their_zone_can_tell_us():
    barns = [barn("none"), barn("empty", timezone=""), barn("self", timezone="America/New_York", source="self_serve_signup", created_at="2026-10-01"),
             barn("other", timezone="America/New_York", updated_at="2026-10-02"), barn("denver", timezone="America/Denver"),
             barn("denver2", timezone="America/Denver"), barn("self_real", timezone="America/Chicago", source="self_serve_signup")]
    out = summarize(barns, [])
    assert out["barns"] == 7 and ids(out["no_zone_stored"]) == ["empty", "none"]
    assert out["new_york_self_serve"] == [{"id": "self", "created_at": "2026-10-01", "saved_since_created": False}]
    assert out["new_york_provisioned"] == [{"id": "other", "created_at": None, "saved_since_created": True}]
    assert out["zones"] == {"America/Denver": 2, "America/Chicago": 1}


def test_a_save_on_the_barn_clock_card_counts_as_a_save():
    out = summarize([barn("clock", timezone="America/New_York", notification_barn_clock_command={"request_id": "r"})], [])
    assert out["new_york_provisioned"][0]["saved_since_created"] is True


def test_only_real_barns_count():
    barns = [barn("real"), {"id": "acct_owner_u1", "name": "Personal"}, barn("typed", account_type="individual_owner"),
             barn("off", status="disabled"), {"id": "unnamed"}]
    out = summarize(barns, [])
    assert out["barns"] == 1 and ids(out["no_zone_stored"]) == ["real"]


def test_a_legacy_zone_is_read_as_the_app_reads_it():
    barns = [barn("moved", timezone="America/Denver", profile_in_barns=True), barn("old_wins", timezone="America/New_York"), barn("old_blank")]
    legacy = [barn("moved", timezone="America/Chicago"), barn("old_wins", timezone="America/Chicago"), barn("old_blank"), barn("legacy_only")]
    out = summarize(barns, legacy)
    assert out["zones"] == {"America/Denver": 1, "America/Chicago": 1}
    assert ids(out["no_zone_stored"]) == ["legacy_only", "old_blank"] and out["barns"] == 4


def test_it_names_no_barn_and_no_person():
    assert "Barn " not in json.dumps(summarize([barn("a"), barn("b", timezone="America/New_York")], []))


def test_it_only_reads():
    on_collections = {node.func.attr for node in ast.walk(ast.parse(SCRIPT.read_text()))
                      if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and isinstance(node.func.value, ast.Attribute)
                      and isinstance(node.func.value.value, ast.Name) and node.func.value.value.id == "db"}
    assert on_collections == {"find"}
