"""A resent care record finishes its first attempt once, and a resent void withdraws nothing more (G-102, G-103).

G-103: complete_task stores the completion, then sets the task's status, then writes its event, with no
transaction. A resend with the same client_completion_id used to answer "deduped" without doing either, so a
failure between the writes left the task open with no event, while the phone's queue counted the 200 as synced.

G-102: for care other than turnout and doses, the void route took client_void_id and expected_completion_id and
used neither. A resend after the first void landed found no closing record and voided a partial instead.

Fake DB (test_community_help), no network, no Mongo.
"""
from __future__ import annotations

import asyncio

import pytest
from fastapi import HTTPException
from pymongo.errors import DuplicateKeyError

from core import care_dose_outcomes as doses
from core import care_task_outcomes as outcomes
from core.care_lifecycle import LIVE_TASK_STATUSES, PLAN_DELETED_FIELD
from task_engine import CompleteBody, TaskEngine

from .test_community_help import GROOM, MANAGER, _seeded_db

CLOSING = ("task.completed", "task.skipped", outcomes.PARTIAL_EVENT)


@pytest.fixture(autouse=True)
def mongo_keys(monkeypatch):
    """The fake refuses what Mongo refuses here: a second row with one _id, a second completion with one task's
    client_completion_id, and a second closing completion; and it sets a dotted path as Mongo does. The outcome
    switch is off unless a test sets it."""
    monkeypatch.delenv(outcomes.ENV, raising=False)
    coll = type(_seeded_db().task_events)
    real_insert = coll.insert_one

    async def create_index(self, keys, **kwargs):
        return kwargs.get("name")

    async def insert_one(self, doc, session=None):
        if "_id" in doc and any(r.get("_id") == doc["_id"] for r in self.rows):
            raise DuplicateKeyError("E11000 duplicate key error index: _id_")
        key = (doc.get("task_id"), doc.get("client_completion_id"))
        if self.name == "task_completions" and any((r.get("task_id"), r.get("client_completion_id")) == key
                                                   for r in self.rows):
            raise DuplicateKeyError("E11000 duplicate key error index: task_id_1_client_completion_id_1")
        claim = doc.get(outcomes.CLAIM_FIELD)
        if self.name == "task_completions" and claim is not None and any(
                r.get(outcomes.CLAIM_FIELD) == claim and r.get("barn_id") == doc.get("barn_id") for r in self.rows):
            raise DuplicateKeyError("E11000 duplicate key: " + outcomes.CLAIM_INDEX)
        return await real_insert(self, doc, session=session)

    real_apply = coll._apply

    def _apply(self, row, update):
        """$set of a dotted path writes into the nested document, as Mongo does."""
        flat = {k: v for k, v in (update.get("$set") or {}).items() if "." not in k}
        for path, value in (update.get("$set") or {}).items():
            if "." in path:
                *parents, leaf = path.split(".")
                node = row
                for part in parents:
                    node = node.setdefault(part, {})
                node[leaf] = value
        real_apply(self, row, {**update, "$set": flat})

    monkeypatch.setattr(coll, "create_index", create_index, raising=False)
    monkeypatch.setattr(coll, "insert_one", insert_one)
    monkeypatch.setattr(coll, "_apply", _apply)


@pytest.fixture
def honest(monkeypatch):
    monkeypatch.setenv(outcomes.ENV, "1")


def _complete(db, ccid, outcome="done", task="task-feed", **body):
    return asyncio.run(TaskEngine(db).complete_task(
        task, CompleteBody(client_completion_id=ccid, outcome=outcome, **body), GROOM))


def _void(db, task="task-feed", **ids):
    try:
        return asyncio.run(TaskEngine(db).void_completion(task, "Recorded on the wrong horse", GROOM, **ids))
    except HTTPException as error:
        return error


def _task(db):
    return next(t for t in db.tasks.rows if t["id"] == "task-feed")


def _completion(db, ccid):
    return next(c for c in db.task_completions.rows if c.get("client_completion_id") == ccid)


def _events(db):
    return [(e["event_type"], e.get("_id"), e["payload_snapshot"].get("completion_id"))
            for e in db.task_events.rows if e.get("task_id") == "task-feed" and e["event_type"] in CLOSING]


def _void_events(db, task="task-feed"):
    return [(e.get("_id"), e["payload_snapshot"].get("voided_completion_id"))
            for e in db.task_events.rows if e.get("task_id") == task and e["event_type"] == "task.voided"]


def _fails_once(monkeypatch, coll, method, matches):
    """The next matching write never reaches the database, as when the first attempt failed there."""
    real, left = getattr(coll, method), [1]

    async def write(doc_or_query, *args, **kwargs):
        if left and matches(doc_or_query, *args):
            left.pop()
            raise RuntimeError("the write never reached the database")
        return await real(doc_or_query, *args, **kwargs)

    monkeypatch.setattr(coll, method, write)


def _status_write_fails_once(monkeypatch, db):
    _fails_once(monkeypatch, db.tasks, "update_one", lambda query, update: "status" in (update.get("$set") or {}))


def _event_write_fails_once(monkeypatch, db):
    _fails_once(monkeypatch, db.task_events, "insert_one", lambda doc: doc.get("event_type") in CLOSING)


@pytest.mark.parametrize("outcome, status, event", [
    ("done", "completed", "task.completed"),
    ("skipped", "skipped", "task.skipped"),
    ("refused", "skipped", "task.skipped"),
])
def test_a_resend_after_the_status_write_failed_closes_the_task_and_writes_its_event(monkeypatch, outcome, status,
                                                                                    event):
    db = _seeded_db()
    _status_write_fails_once(monkeypatch, db)
    with pytest.raises(RuntimeError):
        _complete(db, "groom-feed-0001", outcome)
    stored = _completion(db, "groom-feed-0001")
    assert _task(db)["status"] == "scheduled" and _events(db) == []   # only the completion was stored

    resent = _complete(db, "groom-feed-0001", outcome)

    assert resent["deduped"] is True and resent["completion"]["id"] == stored["id"]
    assert _task(db)["status"] == status, _task(db)
    assert _task(db)["client_completion_id"] == "groom-feed-0001"
    assert resent["task"]["status"] == status
    assert _events(db) == [(event, "evt_" + stored["id"], stored["id"])]


def test_a_resend_after_the_event_write_failed_writes_it_once(monkeypatch):
    db = _seeded_db()
    _event_write_fails_once(monkeypatch, db)
    with pytest.raises(RuntimeError):
        _complete(db, "groom-feed-0002")
    stored = _completion(db, "groom-feed-0002")
    assert _task(db)["status"] == "completed" and _events(db) == []

    _complete(db, "groom-feed-0002")
    _complete(db, "groom-feed-0002")

    assert _events(db) == [("task.completed", "evt_" + stored["id"], stored["id"])]
    assert _task(db)["status"] == "completed"


def test_a_resent_partial_whose_status_write_failed_leaves_the_task_open_with_its_event(monkeypatch, honest):
    db = _seeded_db()
    _status_write_fails_once(monkeypatch, db)
    partial = {"payload_actual": {"reason": "Ran out of hay", "fed_lbs": 4}}
    with pytest.raises(RuntimeError):
        _complete(db, "groom-feed-0003", "partial", **partial)
    stored = _completion(db, "groom-feed-0003")

    _complete(db, "groom-feed-0003", "partial", **partial)

    assert _task(db)["status"] == outcomes.OPEN_STATUS, _task(db)
    assert _task(db)["client_completion_id"] is None   # a progress record never takes the task's closing id
    assert _events(db) == [(outcomes.PARTIAL_EVENT, "evt_" + stored["id"], stored["id"])]


def test_the_first_attempt_writes_its_event_under_the_completions_own_id():
    db = _seeded_db()
    done = _complete(db, "groom-feed-0004")["completion"]
    assert _events(db) == [("task.completed", "evt_" + done["id"], done["id"])]


def test_guard_a_resend_of_an_applied_completion_writes_no_second_event_whatever_id_its_event_has():
    """Passes on main. Catches a resend that looks its event up by the new id alone."""
    db = _seeded_db()
    _complete(db, "groom-feed-0005")
    for row in db.task_events.rows:   # as an event written before events took the completion's id
        if row.get("task_id") == "task-feed":
            row.pop("_id", None)
            row["id"] = "event-written-before-0005"

    _complete(db, "groom-feed-0005")

    assert [kind for kind, _, _ in _events(db)] == ["task.completed"]
    assert _task(db)["status"] == "completed"


def test_guard_a_resend_never_changes_a_task_closed_since(monkeypatch):
    """Passes on main. Catches a resend that sets the status whatever the task's status is now."""
    db = _seeded_db()
    _status_write_fails_once(monkeypatch, db)
    with pytest.raises(RuntimeError):
        _complete(db, "groom-feed-0006")
    _task(db)["status"] = "cancelled"   # the barn cancelled the task before the resend arrived

    resent = _complete(db, "groom-feed-0006")

    assert _task(db)["status"] == "cancelled" and resent["task"]["status"] == "cancelled"


def test_guard_a_resend_of_a_voided_completion_leaves_the_void_standing():
    """Passes on main. Catches a resend that finishes a completion someone has since voided."""
    db = _seeded_db()
    _complete(db, "groom-feed-0007")
    _void(db)
    after_void = _task(db)["status"]

    _complete(db, "groom-feed-0007")

    assert after_void not in {"completed", "skipped"} and _task(db)["status"] == after_void
    assert [kind for kind, _, _ in _events(db)] == ["task.completed"]
    assert _completion(db, "groom-feed-0007")["voided"] is True


def test_guard_the_first_attempt_still_answers_when_a_resend_wrote_its_event_first(monkeypatch):
    """Passes on main. Catches a first attempt that fails on the event a resend already wrote."""
    db = _seeded_db()
    real = db.task_events.insert_one

    async def insert_one(doc, session=None):
        if str(doc.get("_id", "")).startswith("evt_"):
            await real({**doc, "written_by": "the resend"})   # the resend got there first
        return await real(doc, session=session)

    monkeypatch.setattr(db.task_events, "insert_one", insert_one)
    try:
        answer = _complete(db, "groom-feed-0008")
    except DuplicateKeyError as error:
        answer = error

    assert not isinstance(answer, Exception), answer
    assert answer["deduped"] is False and _task(db)["status"] == "completed"
    assert len(_events(db)) == 1


@pytest.mark.parametrize("race", ["own-key", "own-key-switch-on", "closing-claim-first"])
def test_a_resend_that_loses_the_insert_race_still_finishes_the_record(monkeypatch, race):
    """The resend passes the lookup before the first attempt's insert lands, then finds its key taken. Mongo may report
    either index: the record's own key, or, with the switch on, the closing claim first."""
    if race != "own-key":
        monkeypatch.setenv(outcomes.ENV, "1")
    db = _seeded_db()
    rows, real = db.task_completions, db.task_completions.insert_one
    first = {}

    async def insert_one(doc, session=None):
        if not first:   # the first attempt stores the same key a moment earlier, then fails before its status write
            first.update({**doc, "id": "first-attempt-row"})
            await real(dict(first))
        claim = doc.get(outcomes.CLAIM_FIELD)
        if race == "closing-claim-first" and claim and any(r.get(outcomes.CLAIM_FIELD) == claim for r in rows.rows):
            raise DuplicateKeyError("E11000 duplicate key error index: " + outcomes.CLAIM_INDEX)
        return await real(doc, session=session)

    monkeypatch.setattr(rows, "insert_one", insert_one)
    answer = _complete(db, "groom-feed-0041", "done")

    assert answer["deduped"] is True and answer["completion"]["id"] == "first-attempt-row"
    assert (_task(db)["status"], _task(db)["client_completion_id"]) == ("completed", "groom-feed-0041")
    assert answer["task"]["status"] == "completed"
    assert _events(db) == [("task.completed", "evt_first-attempt-row", "first-attempt-row")]


@pytest.mark.parametrize("race", ["own-key", "closing-claim-first"])
def test_a_resend_that_loses_the_insert_race_tells_whoever_a_dose_error_missed(monkeypatch, race):
    """The first attempt stores a medication error, then dies before its notices; the resend that finds its key taken
    has C58 tell them, about the stored record, once (as a resend found by the lookup does). A dose always takes the
    closing claim, so Mongo may report either index first."""
    monkeypatch.setenv(doses.ENV, "1")
    db = _seeded_db()
    rows, real = db.task_completions, db.task_completions.insert_one
    first, told = {}, []

    async def insert_one(doc, session=None):
        if not first:   # the first attempt stores the same key a moment earlier, then dies before its notices
            first.update({**doc, "id": "first-attempt-row"})
            await real(dict(first))
        claim = doc.get(outcomes.CLAIM_FIELD)
        if race == "closing-claim-first" and claim and any(r.get(outcomes.CLAIM_FIELD) == claim for r in rows.rows):
            raise DuplicateKeyError("E11000 duplicate key error index: " + outcomes.CLAIM_INDEX)
        return await real(doc, session=session)

    async def tell(db_, task, completion, user):   # C58's own step: who is told, each once, by the notice's id
        told.append((task["id"], completion["id"], completion["outcome"]))
        return [MANAGER["id"]]

    monkeypatch.setattr(rows, "insert_one", insert_one)
    monkeypatch.setattr(doses, "_tell", tell)
    answer = _complete(db, "groom-med-0041", "issue", task="task-med", payload_actual={"amount": "4 g"},
                       notes="Given the evening dose as well")

    assert told == [("task-med", "first-attempt-row", "issue")]
    assert answer["deduped"] is True and answer["completion"]["id"] == "first-attempt-row"


def test_guard_a_resend_during_the_first_attempts_hooks_leaves_their_facts_on_the_event(monkeypatch):
    """Passes on main. Catches a first attempt that drops its hooks' facts when a resend wrote the event first."""
    db = _seeded_db()
    body = {"payload_actual": {"vet_name": "Dr. Lane", "cost": 120}}
    real_hooks, resent = TaskEngine._post_complete_hooks, []

    async def hooks(self, task, b, completion, user, tenant_id):
        if not resent:   # the phone's resend lands while the first attempt runs its hooks
            resent.append(await TaskEngine(db).complete_task(
                "task-vet", CompleteBody(client_completion_id="groom-vet-0041", outcome="done", **body), GROOM))
        return await real_hooks(self, task, b, completion, user, tenant_id)

    monkeypatch.setattr(TaskEngine, "_post_complete_hooks", hooks)
    first = _complete(db, "groom-vet-0041", "done", task="task-vet", **body)

    assert resent[0]["deduped"] is True and first["deduped"] is False
    events = [e for e in db.task_events.rows if e.get("task_id") == "task-vet" and e["event_type"] == "task.completed"]
    assert len(events) == 1
    assert events[0]["payload_snapshot"].get("vet_name") == "Dr. Lane"
    assert events[0]["payload_snapshot"].get("vet_record_id") == db.vet_records.rows[0]["id"]


def _partial_then_done(db):
    _complete(db, "groom-feed-0011", "partial", payload_actual={"reason": "Ran out of hay", "fed_lbs": 4})
    return _complete(db, "groom-feed-0012", "done")["completion"]


def _both_records(db):
    """The partial and the closing record as stored, so a test can see that a void changed neither."""
    return [dict(_completion(db, ccid)) for ccid in ("groom-feed-0011", "groom-feed-0012")]


def test_a_resent_void_with_its_void_id_withdraws_nothing_more(honest):
    db = _seeded_db()
    closing = _partial_then_done(db)
    first = _void(db, client_void_id="void-feed-0001")
    assert first["voided_completion_id"] == closing["id"]
    status, records = _task(db)["status"], _both_records(db)

    resent = _void(db, client_void_id="void-feed-0001")

    assert not isinstance(resent, HTTPException), resent.detail
    assert resent["voided_completion_id"] == closing["id"] and resent.get("deduped") is True
    assert _completion(db, "groom-feed-0011").get("voided") is not True   # the partial still stands
    assert _both_records(db) == records
    assert _task(db)["status"] == status == outcomes.OPEN_STATUS


def test_a_void_resent_twice_withdraws_nothing_either_time(honest):
    db = _seeded_db()
    closing = _partial_then_done(db)
    _void(db, client_void_id="void-feed-0002")
    records = _both_records(db)

    answers = [_void(db, client_void_id="void-feed-0002") for _ in range(2)]

    assert [None if isinstance(a, HTTPException) else (a["voided_completion_id"], a.get("deduped")) for a in answers] \
        == [(closing["id"], True)] * 2
    assert _both_records(db) == records


def test_a_void_naming_a_record_already_withdrawn_withdraws_nothing(honest):
    db = _seeded_db()
    closing = _partial_then_done(db)
    assert _void(db, expected_completion_id=closing["id"])["voided_completion_id"] == closing["id"]
    status, records = _task(db)["status"], _both_records(db)

    resent = _void(db, expected_completion_id=closing["id"])

    assert isinstance(resent, HTTPException), resent
    assert (resent.status_code, resent.detail) == (404, "No active completion to void")
    assert _completion(db, "groom-feed-0011").get("voided") is not True
    assert _both_records(db) == records   # neither record changed
    assert _task(db)["status"] == status


def test_guard_a_void_id_used_on_another_task_withdraws_that_tasks_record(honest):
    """Passes on main. Catches a void-id lookup that leaves out the task, so one task's void answers for another."""
    db = _seeded_db()
    _complete(db, "groom-feed-0021", "done")
    _void(db, client_void_id="void-shared-0001")
    other = _complete(db, "groom-plain-0021", "done", task="task-custom-plain")["completion"]

    answer = _void(db, task="task-custom-plain", client_void_id="void-shared-0001")

    assert not isinstance(answer, HTTPException), answer.detail
    assert answer["voided_completion_id"] == other["id"] and not answer.get("deduped")
    assert _completion(db, "groom-plain-0021")["voided"] is True


def test_guard_a_void_naming_the_live_record_withdraws_it(honest):
    """Passes on main. Catches a void that refuses the record it names."""
    db = _seeded_db()
    closing = _partial_then_done(db)
    answer = _void(db, expected_completion_id=closing["id"], client_void_id="void-feed-0031")
    assert not isinstance(answer, HTTPException), answer.detail
    assert answer["voided_completion_id"] == closing["id"] and not answer.get("deduped")
    assert _completion(db, "groom-feed-0012")["voided"] is True


def test_a_resent_void_after_its_status_write_failed_reopens_the_task_and_writes_its_event(monkeypatch):
    db = _seeded_db()
    done = _complete(db, "groom-feed-0051", "done")["completion"]
    _status_write_fails_once(monkeypatch, db)
    try:
        _void(db, client_void_id="void-feed-0051")
    except RuntimeError:
        pass   # the record is withdrawn; the task's status and the void's event were never written

    answer = _void(db, client_void_id="void-feed-0051")

    assert _task(db)["status"] not in ("completed", "skipped", "in_progress")
    assert _void_events(db) == [("evt_void_" + done["id"], done["id"])]
    assert not isinstance(answer, HTTPException), answer.detail
    assert answer["voided_completion_id"] == done["id"] and answer.get("deduped") is True


def test_a_resent_void_whose_event_failed_writes_it_and_leaves_a_task_closed_since(monkeypatch):
    db = _seeded_db()
    done = _complete(db, "groom-feed-0071", "done")["completion"]
    _fails_once(monkeypatch, db.task_events, "insert_one", lambda doc, *a, **k: doc.get("event_type") == "task.voided")
    try:
        _void(db, client_void_id="void-feed-0071")
    except RuntimeError:
        pass   # the record is withdrawn and the task reopened; the void's event was never written
    _complete(db, "groom-feed-0072", "done")

    answer = _void(db, client_void_id="void-feed-0071")

    assert not isinstance(answer, HTTPException), answer.detail
    assert answer["voided_completion_id"] == done["id"] and answer.get("deduped") is True
    assert _completion(db, "groom-feed-0072").get("voided") is not True
    assert _task(db)["status"] == "completed"
    assert _void_events(db) == [("evt_void_" + done["id"], done["id"])]


def test_guard_a_resent_void_leaves_a_task_cancelled_since_cancelled(monkeypatch):
    """Passes on main. Catches a resend that finishes a void by reopening a task its plan's deletion cancelled since:
    the missed-care sweep would count it as owed again."""
    db = _seeded_db()
    _complete(db, "groom-feed-0101", "done")
    _fails_once(monkeypatch, db.task_events, "insert_one", lambda doc, *a, **k: doc.get("event_type") == "task.voided")
    try:
        _void(db, client_void_id="void-feed-0101")
    except RuntimeError:
        pass   # the record is withdrawn and the task reopened; the void's event was never written
    deleted = asyncio.run(db.tasks.update_one(   # the plan is deleted: G-092 cancels its live tasks
        {"id": "task-feed", "status": {"$in": LIVE_TASK_STATUSES}},
        {"$set": {"status": "cancelled", PLAN_DELETED_FIELD: "2026-12-26T10:00:00+00:00"}}))
    assert deleted.matched_count == 1

    _void(db, client_void_id="void-feed-0101")

    assert _task(db)["status"] == "cancelled"


def test_a_resent_void_whose_event_failed_writes_it_on_a_task_cancelled_since(monkeypatch):
    db = _seeded_db()
    done = _complete(db, "groom-feed-0121", "done")["completion"]
    _fails_once(monkeypatch, db.task_events, "insert_one", lambda doc, *a, **k: doc.get("event_type") == "task.voided")
    try:
        _void(db, client_void_id="void-feed-0121")
    except RuntimeError:
        pass   # the record is withdrawn and the task reopened; the void's event was never written
    deleted = asyncio.run(db.tasks.update_one(   # the plan is deleted: G-092 cancels its live tasks
        {"id": "task-feed", "status": {"$in": LIVE_TASK_STATUSES}},
        {"$set": {"status": "cancelled", PLAN_DELETED_FIELD: "2026-12-26T10:00:00+00:00"}}))
    assert deleted.matched_count == 1

    answer = _void(db, client_void_id="void-feed-0121")

    assert _void_events(db) == [("evt_void_" + done["id"], done["id"])]
    assert _task(db)["status"] == "cancelled"
    assert not isinstance(answer, HTTPException), answer.detail
    assert (answer["voided_completion_id"], answer.get("deduped")) == (done["id"], True)


def test_two_people_voiding_one_record_at_once_withdraw_it_once(monkeypatch, honest):
    db = _seeded_db()
    closing = _partial_then_done(db)
    rows, real, raced = db.task_completions, db.task_completions.update_one, []

    async def update_one(query, update, *a, **k):
        if not raced and (update.get("$set") or {}).get("voided") is True:   # the manager's void lands first
            raced.append("racing")
            raced[0] = await TaskEngine(db).void_completion(
                "task-feed", "Wrong horse", MANAGER, client_void_id="void-mgr-0081")
        return await real(query, update, *a, **k)

    monkeypatch.setattr(rows, "update_one", update_one)
    answer = _void(db, client_void_id="void-feed-0081")

    assert raced[0]["voided_completion_id"] == closing["id"]
    stored = _completion(db, "groom-feed-0012")
    assert (stored["voided_by_user_id"], stored.get("client_void_id")) == (MANAGER["id"], "void-mgr-0081")
    assert len(_void_events(db)) == 1
    assert _completion(db, "groom-feed-0011").get("voided") is not True
    assert isinstance(answer, HTTPException), answer
    assert (answer.status_code, answer.detail) == (404, "No active completion to void")


def test_one_void_sent_twice_at_once_withdraws_once_and_answers_both(monkeypatch):
    """The phone resends a void while the first attempt is still running; the resend withdraws the record first."""
    db = _seeded_db()
    done = _complete(db, "groom-feed-0111", "done")["completion"]
    rows, real, raced = db.task_completions, db.task_completions.update_one, []

    async def update_one(query, update, *a, **k):
        if not raced and (update.get("$set") or {}).get("voided") is True:   # the resend lands first
            raced.append("racing")
            raced[0] = await TaskEngine(db).void_completion(
                "task-feed", "Recorded on the wrong horse", GROOM, client_void_id="void-feed-0111")
        return await real(query, update, *a, **k)

    monkeypatch.setattr(rows, "update_one", update_one)
    answer = _void(db, client_void_id="void-feed-0111")

    assert _void_events(db) == [("evt_void_" + done["id"], done["id"])]
    assert raced[0]["voided_completion_id"] == done["id"]
    assert not isinstance(answer, HTTPException), answer.detail
    assert (answer["voided_completion_id"], answer.get("deduped")) == (done["id"], True)
    assert _task(db)["status"] not in ("completed", "skipped", "in_progress")


def test_guard_another_persons_void_id_answers_nothing_of_theirs(honest):
    """Passes on main. Catches a void-id lookup that leaves out the person, so one person's void answers another's."""
    db = _seeded_db()
    closing = _partial_then_done(db)
    _void(db, client_void_id="void-feed-0091")

    answer = asyncio.run(TaskEngine(db).void_completion("task-feed", "Wrong horse", MANAGER,
                                                        client_void_id="void-feed-0091"))

    assert answer["voided_completion_id"] != closing["id"] and not answer.get("deduped")
    assert _completion(db, "groom-feed-0011")["voided"] is True
