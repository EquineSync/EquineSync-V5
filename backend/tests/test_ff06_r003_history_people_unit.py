"""FF-06-R003 (Q7): who did each history entry and who recorded it. Pure: no database.

- One person who did and recorded it reads "by"; an accepted member report reads the member as the one who did it and
  the reviewer as the one who recorded it; a correction or a void is its maker's own work.
- No person on record (the system) names nobody; a deleted account reads "Deleted User", never its old name.
"""
from __future__ import annotations

import asyncio

from core import history_people as hp
from core.account_lifecycle import DELETED_NAME

NAMES = {"olive": "Olive Hart", "sam": "Sam Lee"}


KINDS = ("feed", "medication", "identity")


def _done(event_type="task.completed", actor="olive", completion="c1"):
    return {"id": "e1", "event_type": event_type, "category": "feed", "actor_user_id": actor,
            "payload_snapshot": {"completion_id": completion}}


def test_one_person_reads_by():
    assert hp.people_for(_done(), {}, NAMES) == {"by": "Olive Hart"}


def test_an_accepted_member_report_reads_who_did_it_and_who_recorded_it():
    for kind in hp.REPORTED_WORK:
        assert hp.people_for(_done(kind), {"c1": "sam"}, NAMES) == {"done_by": "Sam Lee", "recorded_by": "Olive Hart"}


def test_a_correction_or_a_void_is_its_makers_own_work():
    for kind in ("task.outcome_corrected", "task.voided", "task.reassigned", "horse.correction_applied"):
        assert hp.people_for(_done(kind), {"c1": "sam"}, NAMES) == {"by": "Olive Hart"}


def test_a_report_of_another_completion_or_by_the_recorder_credits_nobody_else():
    assert hp.people_for(_done(completion="c2"), {"c1": "sam"}, NAMES) == {"by": "Olive Hart"}
    assert hp.people_for(_done(actor="sam"), {"c1": "sam"}, NAMES) == {"by": "Sam Lee"}
    assert hp.people_for(_done(completion=None), {"c1": "sam"}, NAMES) == {"by": "Olive Hart"}


def test_the_system_names_nobody():
    for actor in (None, "", "   ", 7):
        assert hp.people_for(_done(actor=actor), {}, NAMES) is None


def test_a_name_that_cannot_be_read_is_left_out_and_the_other_kept():
    # The member did it and can't be named: the reviewer only recorded it, so is never credited with the work.
    assert hp.people_for(_done(), {"c1": "gone"}, NAMES) == {"recorded_by": "Olive Hart"}
    assert hp.people_for(_done(actor="gone"), {"c1": "sam"}, NAMES) == {"by": "Sam Lee"}
    assert hp.people_for(_done(actor="gone"), {}, NAMES) is None


class _Cursor:
    def __init__(self, rows):
        self.rows = rows

    async def to_list(self, _n):
        return list(self.rows)


class _Collection:
    def __init__(self, rows):
        self.rows, self.queries = rows, []

    def find(self, query, _projection=None):
        self.queries.append(query)
        wanted = query.get("id", query.get("completion_id", {})).get("$in", [])
        return _Cursor([r for r in self.rows if r.get("id", r.get("completion_id")) in wanted])


class _Db:
    def __init__(self, users, reports=()):
        self.users = _Collection(users)
        self.reports = _Collection(list(reports))

    def __getitem__(self, name):
        assert name == "community_help_reports"
        return self.reports


def test_attach_names_each_item_and_a_deleted_account_reads_deleted_user():
    db = _Db([{"id": "olive", "full_name": "Olive Hart", "account_status": "active"},
              {"id": "sam", "full_name": "Sam Lee", "account_status": "deleted"},
              {"id": "blank", "full_name": "  ", "account_status": "active"}],
             [{"completion_id": "c1", "reported_by_user_id": "sam", "barn_id": "b", "status": "approved"}])
    items = [_done(), {"id": "sys", "event_type": "task.created", "category": "feed", "payload_snapshot": {}},
             {"id": "e3", "event_type": "task.voided", "category": "medication", "actor_user_id": "blank", "payload_snapshot": {}}]
    out = asyncio.run(hp.attach(db, items, barn_id="b", kinds=KINDS))
    assert out[0]["people"] == {"done_by": DELETED_NAME, "recorded_by": "Olive Hart"}
    assert "people" not in out[1] and "people" not in out[2]
    assert out[1] is items[1]   # an unnamed item is returned as it was
    assert db.reports.queries[0]["completion_id"] == {"$in": ["c1"]}   # only reported work is looked up


def test_attach_with_no_people_reads_no_accounts():
    db = _Db([])
    assert asyncio.run(hp.attach(db, [{"id": "sys", "event_type": "task.created", "category": "feed"}], barn_id="b",
                                 kinds=KINDS)) == [{"id": "sys", "event_type": "task.created", "category": "feed"}]
    assert db.users.queries == [] and db.reports.queries == []


def test_a_row_outside_the_historys_own_records_is_never_named_or_looked_up():
    db = _Db([{"id": "olive", "full_name": "Olive Hart", "account_status": "active"}])
    notice = {"id": "n1", "event_type": "message.received", "category": "message", "actor_user_id": "olive",
              "payload_snapshot": {"title": "New message"}}
    assert asyncio.run(hp.attach(db, [notice], barn_id="b", kinds=KINDS)) == [notice]
    assert db.users.queries == []


def test_staff_read_names_and_nobody_reads_them_without_a_horse():
    assert asyncio.run(hp.reads_names(None, {"id": "x"}, None, staff=True)) is True
    assert asyncio.run(hp.reads_names(None, {"id": "x"}, None, staff=False)) is False
