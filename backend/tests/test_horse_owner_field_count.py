"""backend/scripts/horse_owner_field_count.py: the founder's read-only count of rows older transfers left behind."""
import asyncio
import json
import os
import subprocess
import sys
from copy import deepcopy
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "horse_owner_field_count.py"
sys.path.insert(0, str(SCRIPT.parent))
import horse_owner_field_count as counter  # noqa: E402

CLEAN = {"id": "h-clean", "barn_id": "barn-a", "owner_id": "u-owner", "primary_owner_id": "u-owner",
         "owner_user_id": "u-owner", "secondary_owner_ids": ["u-co"], "owner_user_ids": ["u-owner", "u-co"],
         "removed_custodian_user_ids": ["u-manager"]}
HORSES = [
    CLEAN,
    # No list at all, and a list a move left null.
    {"id": "h-bare", "barn_id": "barn-a", "owner_id": "u-owner"},
    {"id": "h-moved", "barn_id": "barn-b", "owner_id": "u-owner", "removed_custodian_user_ids": None},
    # Received the horse while on the list.
    {"id": "h-on-list", "barn_id": "barn-a", "owner_id": "u-new", "removed_custodian_user_ids": ["u-new"]},
    # A co-owner on the list, in a list field.
    {"id": "h-co", "barn_id": "barn-a", "owner_id": "u-owner", "secondary_owner_ids": ["u-co"],
     "removed_custodian_user_ids": ["u-co"]},
    # The completed note wrote only owner_id: the seller is left and the new owner never removed them.
    {"id": "h-note", "barn_id": "barn-b", "owner_id": "u-new", "primary_owner_id": "u-seller"},
    # The accept left owner_user_ids, and the new owner then removed the seller.
    {"id": "h-accept", "barn_id": "barn-b", "owner_id": "u-new", "primary_owner_id": "u-new",
     "owner_user_ids": ["u-seller"], "removed_custodian_user_ids": ["u-seller"]},
    # Sold and bought back: the current owner is no former owner.
    {"id": "h-back", "barn_id": "barn-b", "owner_id": "u-seller", "primary_owner_id": "u-seller"},
    # Malformed fields are counted past, not crashed on.
    {"id": "h-odd", "barn_id": "barn-b", "owner_id": None, "secondary_owner_ids": "u-text", "owner_user_ids": [None, 7]},
    # No barn, and ids of the wrong type: counted past, and not matched to a transfer with no horse.
    {"id": "h-nobarn", "owner_id": "u-owner"},
    {"id": ["h-list"], "barn_id": ["barn-a"], "owner_id": "u-new", "primary_owner_id": "u-new", "owner_user_ids": ["u-loose"]},
]
NOTES = [{"id": "t1", "horse_id": "h-note", "from_owner_id": "u-seller", "status": "completed"},
         {"id": "t2", "horse_id": "h-back", "from_owner_id": "u-seller", "status": "completed"},
         {"id": "t4", "horse_id": ["h-list"], "from_owner_id": "u-loose", "status": "completed"},
         {"id": "t5", "from_owner_id": "u-loose", "status": "completed"},
         # A pending note has moved nothing.
         {"id": "t3", "horse_id": "h-clean", "from_owner_id": "u-co", "status": "pending"}]
REQUESTS = [{"id": "r1", "horse_id": "h-accept", "from_owner_user_id": "u-seller", "status": "accepted"},
            {"id": "r2", "horse_id": "h-clean", "from_owner_user_id": "u-co", "status": "pending_acceptance"}]


class Cursor:
    def __init__(self, rows):
        self.rows = iter(rows)

    def __aiter__(self):
        return self

    async def __anext__(self):
        try:
            return next(self.rows)
        except StopIteration:
            raise StopAsyncIteration


class ReadOnly:
    """find only: any write the script tried would raise AttributeError."""
    def __init__(self, rows):
        self.rows = rows

    def find(self, query, projection):
        assert projection.get("_id") == 0
        chosen = [r for r in self.rows if all(r.get(k) == v for k, v in query.items())]
        return Cursor([{k: deepcopy(v) for k, v in r.items() if k in projection} for r in chosen])


class DB:
    def __init__(self):
        self.horses, self.horse_transfers = ReadOnly(HORSES), ReadOnly(NOTES)
        self.horse_transfer_requests = ReadOnly(REQUESTS)


def result():
    return asyncio.run(counter.count(DB()))


def test_the_counts_per_barn():
    assert result()["barns"] == {
        "barn-a": {"horses": 4, "owner_on_the_list": 2, "owner_fields_disagree": 0,
                   "former_owner_still_named": 0, "former_owner_on_the_list": 0},
        "barn-b": {"horses": 5, "owner_on_the_list": 1, "owner_fields_disagree": 1,
                   "former_owner_still_named": 2, "former_owner_on_the_list": 1},
        "unknown": {"horses": 2, "owner_on_the_list": 0, "owner_fields_disagree": 0,
                    "former_owner_still_named": 0, "former_owner_on_the_list": 0}}


def test_the_totals_add_up():
    assert result()["totals"] == {"horses": 11, "owner_on_the_list": 3, "owner_fields_disagree": 1,
                                  "former_owner_still_named": 2, "former_owner_on_the_list": 1}


def test_it_names_no_person_and_no_horse():
    printed = json.dumps(result())
    assert "u-" not in printed and "h-" not in printed


@pytest.mark.parametrize("env,code", [({}, 2), ({"MONGO_URL": "mongodb://u:S3cret@bad host", "DB_NAME": "x"}, 1)],
                         ids=["unset", "malformed"])
def test_a_failure_never_echoes_the_connection_string(env, code):
    base = {k: v for k, v in os.environ.items() if k not in ("MONGO_URL", "DB_NAME")}
    run = subprocess.run([sys.executable, str(SCRIPT)], env={**base, **env}, capture_output=True, text=True, timeout=60)
    assert run.returncode == code
    assert "S3cret" not in run.stdout + run.stderr
