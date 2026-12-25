"""G-071: core/shared_visit_records on its own: which records it holds, what it holds, and how it widens a read.

No app, no database.
"""
from __future__ import annotations

import copy

import pytest

from core import shared_visit_records as svr

ROW = {"id": "v", "horse_id": "h-a", "horse_ids": ["h-a", "h-b"], "title": "Both, A's owner pays", "notes": "about A",
       "cost": 90.0, "document_url": "https://x.test/a.pdf", "vet_name": "Vale", "type": "exam", "date": "2026-12-01"}


def test_a_record_whose_every_horse_is_the_readers_is_returned_as_it_is():
    assert svr.for_reader(ROW, {"h-a", "h-b"}, svr.VET) is ROW


def test_a_record_for_one_horse_named_only_by_horse_id_is_not_shared():
    alone = {k: v for k, v in ROW.items() if k != "horse_ids"}
    assert svr.for_reader(alone, {"h-a"}, svr.VET) is alone


@pytest.mark.parametrize("odd", [["h-b", None], ["h-b", 7], "h-b"])
def test_anything_on_the_record_that_is_not_a_horse_id_counts_as_another_horse(odd):
    got = svr.for_reader({**ROW, "horse_id": "h-b", "horse_ids": odd}, {"h-b"}, svr.VET)
    assert got["cost"] is None and got["title"] == "Vet visit"


def test_every_key_stays_and_only_what_the_whole_visit_typed_or_paid_is_held():
    got = svr.for_reader(ROW, {"h-b"}, svr.VET)
    assert set(got) == set(ROW) | {"notes_state"}
    assert got == {**ROW, "horse_id": "h-b", "horse_ids": ["h-b"], "title": "Vet visit", "notes": svr.SHARED_NOTE,
                   "notes_state": "shared_task", "cost": None, "document_url": None}


def test_no_note_reads_as_no_note():
    """The sentence says the barn recorded a note, so a visit with none doesn't get it."""
    got = svr.for_reader({**ROW, "notes": ""}, {"h-b"}, svr.VET)
    assert got["notes"] == "" and "notes_state" not in got


def test_a_farrier_visit_has_no_title_added():
    row = {"id": "f", "horse_id": "h-a", "horse_ids": ["h-a", "h-b"], "trim_notes": "A's crack", "cost": 60.0,
           "shoes_on": ["front"]}
    got = svr.for_reader(row, {"h-b"}, svr.FARRIER)
    assert "title" not in got and got["shoes_on"] == ["front"] and got["trim_notes"] == svr.SHARED_NOTE


def test_the_callers_row_is_not_changed():
    before = copy.deepcopy(ROW)
    svr.for_reader(ROW, {"h-b"}, svr.VET)
    assert ROW == before


@pytest.mark.parametrize("condition", ["h-b", {"$in": ["h-b", "h-c"]}])
def test_a_condition_naming_horses_matches_horse_ids_too(condition):
    assert svr.listing_every_horse({"barn_id": "b", "horse_id": condition}) == {
        "barn_id": "b", "$or": [{"horse_id": condition}, {"horse_ids": condition}]}


@pytest.mark.parametrize("condition", [{"$nin": ["h-x"]}, {"$ne": "h-x"}, None])
def test_a_fence_is_left_as_it_is(condition):
    """On horse_ids a $nin would match every record that lists none."""
    query = {"barn_id": "b", "horse_id": condition}
    assert svr.listing_every_horse(query) == query


def test_a_query_that_already_has_an_or_keeps_it_beside_the_horse_clause():
    query = {"$or": [{"barn_id": "b"}, {"barn_id": None}], "horse_id": "h-b"}
    assert svr.listing_every_horse(query) == {"$or": [{"barn_id": "b"}, {"barn_id": None}],
                                              "$and": [{"$or": [{"horse_id": "h-b"}, {"horse_ids": "h-b"}]}]}


def test_each_grant_of_several_is_widened_and_the_callers_query_is_not_changed():
    grants = {"$or": [{"horse_id": "h-a", "barn_id": "b1"}, {"horse_id": "h-b", "barn_id": "b2"}]}
    before = copy.deepcopy(grants)
    assert svr.listing_every_horse(grants) == {"$or": [
        {"barn_id": "b1", "$or": [{"horse_id": "h-a"}, {"horse_ids": "h-a"}]},
        {"barn_id": "b2", "$or": [{"horse_id": "h-b"}, {"horse_ids": "h-b"}]}]}
    assert grants == before


def test_a_farrier_visits_notes_are_held_as_its_trim_notes_are():
    row = {"id": "f", "horse_id": "h-a", "horse_ids": ["h-a", "h-b"], "trim_notes": "A's crack", "notes": "A's bill",
           "cost": 60.0}
    got = svr.for_reader(row, {"h-b"}, svr.FARRIER)
    assert got["trim_notes"] == svr.SHARED_NOTE and got["notes"] == svr.SHARED_NOTE and got["cost"] is None


def test_the_horse_being_read_is_named_before_another_of_the_readers_horses():
    row = {**ROW, "horse_ids": ["h-a", "h-b", "h-c"]}
    assert svr.for_reader(row, {"h-a", "h-b"}, svr.VET, prefer="h-b")["horse_id"] == "h-b"
    assert svr.for_reader(row, {"h-a", "h-b"}, svr.VET)["horse_id"] == "h-a"
    assert svr.for_reader(row, {"h-a", "h-b"}, svr.VET, prefer="h-c")["horse_id"] == "h-a"   # not hers: not named
