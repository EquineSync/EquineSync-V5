"""21k follow-up, before merge_moves_records goes on (the lead's review of #1531, 17 Nov 2026).

1. An occurrence a person touched is never ended with its template: one moved on its own (occurrence_exception) or
   reassigned (last_reassignment), as a template edit keeps them (care_recurrence.replaceable_filter, FF-21-R003). It
   moves with the horse and is listed in the preview to check.
3. A due or overdue occurrence of an ended template is paired by slot with the kept template's own: where the kept
   template has that slot, it is a double and ends; where it doesn't, it moves as open work.
7. A missing priority is "standard", as task_engine writes it.
Real app and Mongo.
"""
from __future__ import annotations

from datetime import timedelta

import pytest

from test_merge_same_work import _ended, _merged, _preview, _seed, _soon, _task, _tpl, switched_on  # noqa: F401 (autouse)


def _pair(db):
    db.task_templates.insert_many([_tpl("kept", "h_main"), _tpl("dup", "h_dup")])


# -- 1: touched occurrences ------------------------------------------------------------------------------------------

@pytest.mark.parametrize("touch", [{"occurrence_exception": True, "occurrence_key": "slot"},
                                   {"last_reassignment": {"id": "re_1", "to": "someone"}}],
                         ids=["moved_on_its_own", "reassigned"])
def test_a_touched_future_occurrence_is_never_ended_with_its_template(client, isolated_app_database, touch):
    db = isolated_app_database
    _seed(db)
    _pair(db)
    later = _soon(3)
    db.tasks.insert_many([
        _task("i_plain", "h_dup", later, template_id="dup", category="turnout", title="Turn out to the big field"),
        _task("i_touched", "h_dup", later + timedelta(hours=2), template_id="dup", category="turnout",
              title="Turn out to the big field", **touch)])
    assert any(item.get("why") == "touched" for item in _preview(client)["same_work"]["check"])
    assert _merged(client)["state"] == "completed"
    assert db.task_templates.find_one({"id": "dup"})["active"] is False
    assert db.tasks.find_one({"id": "i_plain"})["status"] == "cancelled"
    touched = db.tasks.find_one({"id": "i_touched"})
    assert (touched["status"], touched["linked_horse_ids"]) == ("scheduled", ["h_main"])   # moved with the horse
    entry = next(e for (c, _), e in _ended(db).items() if c == "task_templates")
    assert [c["id"] for c in entry["cancelled"]] == ["i_plain"]


# -- 3: due occurrences paired by slot -------------------------------------------------------------------------------

def test_a_due_occurrence_whose_slot_the_kept_template_has_ends_and_one_without_moves(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    _pair(db)
    due, lonely = _soon(-1), _soon(-2)
    db.tasks.insert_many([
        _task("k_due", "h_main", due, template_id="kept", category="turnout", title="Turn out to the big field"),
        _task("d_due", "h_dup", due, template_id="dup", category="turnout", title="Turn out to the big field"),
        _task("d_lonely", "h_dup", lonely, template_id="dup", category="turnout", title="Turn out to the big field")])
    assert _merged(client)["state"] == "completed"
    doubled = db.tasks.find_one({"id": "d_due"})
    assert (doubled["status"], doubled["cancel_reason"], doubled["duplicate_of"]) == ("cancelled", "merged_duplicate", "kept")
    assert doubled["linked_horse_ids"] == ["h_dup"]   # ends where it was
    moved = db.tasks.find_one({"id": "d_lonely"})
    assert (moved["status"], moved["linked_horse_ids"]) == ("scheduled", ["h_main"])
    assert db.tasks.find_one({"id": "k_due"})["status"] == "scheduled"


def test_a_due_occurrence_paired_with_a_finished_kept_one_still_ends(client, isolated_app_database):
    """The kept template's slot was done: the merged copy of it is still the same work, not new work."""
    db = isolated_app_database
    _seed(db)
    _pair(db)
    due = _soon(-1)
    db.tasks.insert_many([
        _task("k_done", "h_main", due, template_id="kept", status="completed"),
        _task("d_due", "h_dup", due, template_id="dup")])
    assert _merged(client)["state"] == "completed"
    assert db.tasks.find_one({"id": "d_due"})["status"] == "cancelled"


def test_a_touched_due_occurrence_moves_even_where_the_kept_template_has_its_slot(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    _pair(db)
    due = _soon(-1)
    db.tasks.insert_many([
        _task("k_due", "h_main", due, template_id="kept"),
        _task("d_due", "h_dup", due, template_id="dup", last_reassignment={"id": "re_2", "to": "someone"})])
    assert _merged(client)["state"] == "completed"
    moved = db.tasks.find_one({"id": "d_due"})
    assert (moved["status"], moved["linked_horse_ids"]) == ("scheduled", ["h_main"])


# -- 7: a missing priority is "standard" -----------------------------------------------------------------------------

@pytest.mark.parametrize("dup_priority", [None, "standard"], ids=["missing", "standard"])
def test_a_missing_priority_matches_standard(client, isolated_app_database, dup_priority):
    db = isolated_app_database
    _seed(db)
    extra = {} if dup_priority is None else {"priority": dup_priority}
    db.task_templates.insert_many([_tpl("kept", "h_main", priority="standard"), _tpl("dup", "h_dup", **extra)])
    assert _merged(client)["state"] == "completed"
    assert db.task_templates.find_one({"id": "dup"})["active"] is False
