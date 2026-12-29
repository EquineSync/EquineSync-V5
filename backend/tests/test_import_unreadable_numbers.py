"""A number an import can't use never reaches a barn's records.

inf and nan parse as numbers, but no response can carry them, so one stored in height_hands failed the whole barn's horse
list while the import reported success. A number too large to store read as ready, then stopped the batch at commit.
Through the real preview, commit and list routes. Real app and MongoDB.
"""
from __future__ import annotations

import pytest

from core.onboarding_import_kinds import AGE_OUT_OF_RANGE, _maybe_float
from test_c103_minor_owner_writes import _headers, _seed

MANAGER = _headers("manager", "barn_manager")


def preview(client, kind, csv_text):
    response = client.post("/api/onboarding/csv-preview", headers=MANAGER, json={"kind": kind, "csv_text": csv_text})
    assert response.status_code == 200, response.text
    return response.json()


def commit(client, kind, rows):
    response = client.post("/api/onboarding/csv-commit", headers=MANAGER, json={"kind": kind, "rows": rows, "reviewed": True})
    assert response.status_code == 200, response.text
    return response.json()


def imported(client, kind, csv_text):
    return commit(client, kind, preview(client, kind, csv_text)["rows"])


@pytest.fixture
def world(client, isolated_app_database):
    _seed(isolated_app_database, client)
    return isolated_app_database


@pytest.mark.parametrize("cell", ["inf", "-inf", "Infinity", "nan", "NaN"])
def test_a_height_that_can_t_be_sent_back_doesn_t_break_the_barn_s_horse_list(client, world, cell):
    assert imported(client, "horses", f"name,height_hands\nProbe,{cell}\n")["created"] == 1
    assert world.horses.find_one({"name": "Probe"})["height_hands"] is None
    listed = client.get("/api/horses", headers=MANAGER)
    assert listed.status_code == 200 and "Probe" in [h["name"] for h in listed.json()]


@pytest.mark.parametrize("cell, stored", [("15.2", 15.2), ("1e308", 1e308), ("", None), ("abc", None)], ids=str)
def test_a_height_that_can_be_read_still_is(client, world, cell, stored):
    imported(client, "horses", f"name,height_hands\nProbe,{cell}\n")
    assert world.horses.find_one({"name": "Probe"})["height_hands"] == stored
    assert client.get("/api/horses", headers=MANAGER).status_code == 200


def test_feed_amounts_read_as_none_given(client, world):
    assert imported(client, "feed_templates", "meal,hay_lbs,grain_lbs\nmorning,inf,nan\n")["created"] == 1
    row = world.feed_templates.find_one({"meal": "morning"})
    assert (row["hay_lbs"], row["grain_lbs"]) == (None, None)   # not set, never 0 (FF-05-R002-A)


def test_inventory_numbers_read_as_none_given_and_a_cost_stays_unknown(client, world):
    assert imported(client, "inventory", "category,name,reorder_at,cost_per_unit\nfeed,Probe,inf,nan\n")["created"] == 1
    row = world.inventory.find_one({"name": "Probe"})
    assert row["reorder_at"] == 0 and row["cost_per_unit"] is None


@pytest.mark.parametrize("value", [float("inf"), float("-inf"), float("nan"), "abc", "", None], ids=str)
def test_the_helper_reads_these_as_nothing(value):
    assert _maybe_float(value) is None


@pytest.mark.parametrize("value, number", [("15.2", 15.2), (3, 3.0), ("0", 0.0), ("-1.5", -1.5), ("1e308", 1e308)], ids=str)
def test_the_helper_still_reads_a_number(value, number):
    assert _maybe_float(value) == number


@pytest.mark.parametrize("kind, header, name", [("horses", "name,age", "Probe"), ("riders", "full_name,age", "Probe")], ids=["horse", "rider"])
@pytest.mark.parametrize("age", ["1e300", "99999999999999999999999999", "121", "-1"])
def test_an_age_that_can_t_be_real_is_an_error_in_the_preview_not_a_stuck_batch(client, world, kind, header, name, age):
    reviewed = preview(client, kind, f"{header}\n{name},{age}\n")
    assert [(r["status"], r["messages"]) for r in reviewed["row_reviews"]] == [("error", [AGE_OUT_OF_RANGE])]
    assert reviewed["review_summary"]["ready"] == 0


def test_the_other_rows_in_the_file_still_import(client, world):
    reviewed = preview(client, "horses", "name,age\nGood,12\nBad,1e300\nAlso Good,\n")
    assert [r["status"] for r in reviewed["row_reviews"]] == ["ready", "error", "ready"]
    done = commit(client, "horses", reviewed["rows"])  # all three, as a stale preview would send them
    assert (done["created"], done["errors"], done["pending"]) == (2, 1, 0)
    assert world.horses.count_documents({"name": {"$in": ["Good", "Also Good"]}}) == 2 and world.horses.count_documents({"name": "Bad"}) == 0


@pytest.mark.parametrize("age", ["0", "12", "120", "", "abc"])
def test_a_real_age_or_a_blank_one_isn_t_refused(client, world, age):
    assert preview(client, "horses", f"name,age\nProbe,{age}\n")["row_reviews"][0]["status"] == "ready"


def test_an_adult_rider_of_120_still_imports_and_a_child_is_still_held(client, world):
    assert preview(client, "riders", "full_name,age\nOld,120\n")["row_reviews"][0]["status"] == "ready"
    assert preview(client, "riders", "full_name,age\nYoung,12\n")["row_reviews"][0]["status"] == "hold"
