"""FF-43-R004 PR 3f: a Health Care Logs dose correction (dose A) writes its correction record (core/corrections.py),
through the real app on ``PATCH`` and ``DELETE /api/feature-modules/medication-logs/records/{id}`` (routes/backlog.py
``_update_record`` and the archive route).

A record is written only with both ``IDENTITY_FEATURES=audit_context`` and ``correction_record_dose`` on (the lead,
point 5): four combinations. With both on, the dose record's change, its record and the backlog's audit row of it are
stored in one transaction, or none is; the audit row is stored under the id the record names, and names the record. The
record copies the correction entry the dose record's own history keeps (C59): an edit's changed fields, or an archive
(``archived_at``), with their values before and after and the reason. What allowed it: barn management by its role,
otherwise the person who recorded it, within the day.

Real app and MongoDB, on a replica set."""
from __future__ import annotations

import pytest
from pymongo.errors import OperationFailure

from core import corrections as records
from core import dose_corrections
import test_dose_record_corrections as base
from test_dose_record_corrections import BARN, DOSE, _archive, _patch, _seed, _stored

barn = base.barn   # the dose tests' own fixture

KIND = "correction_record_dose"
SWITCHES = [None, "audit_context", KIND, f"audit_context,{KIND}"]
REASON = "Typed 1 g for 2 g"


def _switch(monkeypatch, value):
    if value is None:
        monkeypatch.delenv("IDENTITY_FEATURES", raising=False)
    else:
        monkeypatch.setenv("IDENTITY_FEATURES", value)


def _both_on(value) -> bool:
    return value is not None and {"audit_context", KIND} <= set(value.split(","))


def _records(db):
    return list(db[records.COLLECTION].find({}, {"_id": 0}))


def _audit_rows(db, record_id, action):
    return list(db.backlog_audit_events.find({"record_id": record_id, "action": action}, {"_id": 0}))


def _sessions_given(monkeypatch):
    """The session each cas_fields call is given (None: none), still running the real one."""
    from core import onboarding_commands
    given = []
    real = onboarding_commands.cas_fields

    async def spy(*args, **kwargs):
        given.append(kwargs.get("session"))
        return await real(*args, **kwargs)
    monkeypatch.setattr(onboarding_commands, "cas_fields", spy)
    return given


def _commit_then_lose_the_answer(monkeypatch):
    """The first commit is applied, then its answer is lost, as the driver reports it; later commits are as they are."""
    from motor.motor_asyncio import AsyncIOMotorClientSession
    real = AsyncIOMotorClientSession.commit_transaction
    lost = []

    async def commit(session):
        await real(session)
        if not lost:
            lost.append(True)
            error = OperationFailure("synthetic: the commit's answer was lost", code=91)
            error._add_error_label("UnknownTransactionCommitResult")
            raise error
    monkeypatch.setattr(AsyncIOMotorClientSession, "commit_transaction", commit)


def _answered(send):
    try:
        answer = send()
    except Exception as error:   # noqa: BLE001
        return type(error).__name__, None
    return answer.status_code, answer.json().get("detail")


def _edit(data=None):
    return {**DOSE, "status": "administered", "dosage": "2 g", **(data or {})}


@pytest.mark.parametrize("switches", SWITCHES)
def test_a_dose_correction_writes_its_record_only_with_both_switches_on(switches, client, barn, monkeypatch):
    db, people = barn
    record_id = _seed(db)
    _switch(monkeypatch, switches)
    given = _sessions_given(monkeypatch)
    answer = _patch(client, people["groom"], record_id, _edit(), reason=REASON)
    assert answer.status_code == 200, answer.text
    assert _stored(db, record_id)["data"]["dosage"] == "2 g"
    (row,) = _audit_rows(db, record_id, "record_updated")
    found = _records(db)
    if not _both_on(switches):
        assert found == [] and "correction_record" not in row["metadata"]
        assert given == [None]   # as before: no session, no transaction
        return
    assert len(given) == 1 and given[0] is not None
    (record,) = found
    assert record["audit_action_id"] == row["id"]
    assert row["metadata"]["correction_record"] == {"id": record["id"], "fields": ["dosage"]}


def test_the_record_copies_the_correction_its_own_history_keeps(client, barn, monkeypatch):
    db, people = barn
    record_id = _seed(db)
    _switch(monkeypatch, f"audit_context,{KIND}")
    assert _patch(client, people["groom"], record_id, _edit(), reason=REASON).status_code == 200
    (record,) = _records(db)
    entry = _stored(db, record_id)["corrections"][-1]
    assert {key: record[key] for key in ("kind", "target", "fields", "before", "after", "reason", "operator",
                                         "authority", "retry_key")} == {
        "kind": "dose", "target": {"resource_type": "medication_administration_log", "id": record_id, "barn_id": BARN},
        "fields": ["dosage"], "before": entry["before"], "after": entry["after"], "reason": {"text": REASON},
        "operator": {"user_id": "dose_groom", "role": "groom", "platform_role": None},
        "authority": {"kind": "self", "ref": "dose_groom"}, "retry_key": None}
    assert (entry["before"], entry["after"]) == ({"dosage": "1 g"}, {"dosage": "2 g"})


def test_a_correction_by_barn_management_is_recorded_by_its_role(client, barn, monkeypatch):
    db, people = barn
    record_id = _seed(db, hours_ago=48)   # past the recorder's day: management only
    _switch(monkeypatch, f"audit_context,{KIND}")
    assert _patch(client, people["manager"], record_id, _edit(), reason=REASON).status_code == 200
    (record,) = _records(db)
    assert record["authority"] == {"kind": "barn_role", "ref": "barn_manager"}


def test_archiving_a_dose_record_writes_its_record(client, barn, monkeypatch):
    db, people = barn
    record_id = _seed(db)
    _switch(monkeypatch, f"audit_context,{KIND}")
    answer = _archive(client, people["groom"], record_id, reason="Entered on the wrong horse")
    assert answer.status_code == 200, answer.text
    stored = _stored(db, record_id)
    (record,) = _records(db)
    (row,) = _audit_rows(db, record_id, "record_archived")
    assert (record["fields"], record["before"], record["after"], record["reason"]) == (
        ["archived_at"], {"archived_at": None}, {"archived_at": stored["archived_at"]},
        {"text": "Entered on the wrong horse"})
    assert record["audit_action_id"] == row["id"]
    assert row["metadata"]["correction_record"] == {"id": record["id"], "fields": ["archived_at"]}


def test_a_plan_becoming_a_dose_record_is_no_correction_and_writes_no_record(client, barn, monkeypatch):
    db, people = barn
    record_id = _seed(db, status="planned", stamped=False)
    _switch(monkeypatch, f"audit_context,{KIND}")
    answered = _answered(lambda: _patch(client, people["groom"], record_id, {**DOSE, "status": "administered"}))
    assert answered[0] == 200, answered
    assert _stored(db, record_id).get("recorded_by") == "dose_groom" and _records(db) == []


def test_a_store_failure_in_the_transaction_leaves_neither_the_change_nor_the_record_nor_the_audit_row(
        client, barn, monkeypatch):
    db, people = barn
    record_id = _seed(db)
    _switch(monkeypatch, f"audit_context,{KIND}")
    seen = []

    async def write(motor_db, row, *, session=None):
        stored = await motor_db.medication_administration_logs.find_one({"id": record_id}, session=session)
        seen.append({"in_transaction": bool(getattr(session, "in_transaction", False)),
                     "dosage": stored["data"]["dosage"]})
        raise OperationFailure("synthetic", code=2)
    monkeypatch.setattr(records, "write", write)
    answered = _answered(lambda: _patch(client, people["groom"], record_id, _edit(), reason=REASON))
    assert answered == (503, dose_corrections.NOT_SAVED)
    assert seen == [{"in_transaction": True, "dosage": "2 g"}]
    stored = _stored(db, record_id)
    assert stored["data"]["dosage"] == "1 g" and "corrections" not in stored
    assert (_records(db), _audit_rows(db, record_id, "record_updated")) == ([], [])


def test_an_archive_the_store_refuses_leaves_the_dose_record_on_the_log(client, barn, monkeypatch):
    db, people = barn
    record_id = _seed(db)
    _switch(monkeypatch, f"audit_context,{KIND}")

    async def write(motor_db, row, *, session=None):
        raise OperationFailure("synthetic", code=2)
    monkeypatch.setattr(records, "write", write)
    answered = _answered(lambda: _archive(client, people["groom"], record_id, reason="Entered on the wrong horse"))
    assert answered == (503, dose_corrections.NOT_SAVED)
    assert not _stored(db, record_id).get("archived_at")
    assert (_records(db), _audit_rows(db, record_id, "record_archived")) == ([], [])


def test_a_correction_the_rule_refuses_writes_nothing(client, barn, monkeypatch):
    """Another groom, within the day: refused by the check (403), before any record is built."""
    db, people = barn
    record_id = _seed(db)
    _switch(monkeypatch, f"audit_context,{KIND}")
    assert _patch(client, people["other_groom"], record_id, _edit(), reason=REASON).status_code == 403
    assert _stored(db, record_id)["data"]["dosage"] == "1 g" and _records(db) == []


def test_a_resend_after_a_commit_whose_answer_was_lost_finds_the_correction_made_and_writes_no_second_record(
        client, barn, monkeypatch):
    """No retry key (point 4). The same change sent again finds it already made: nothing changes, so nothing is
    written, and the answer is the record as stored, the correction in it."""
    db, people = barn
    record_id = _seed(db)
    _switch(monkeypatch, f"audit_context,{KIND}")
    _commit_then_lose_the_answer(monkeypatch)
    first = _answered(lambda: _patch(client, people["groom"], record_id, _edit(), reason=REASON))
    assert first == (503, dose_corrections.UNCONFIRMED)
    again = _patch(client, people["groom"], record_id, _edit(), reason=REASON)
    assert again.status_code == 200
    assert again.json()["data"]["dosage"] == "2 g" and len(again.json()["corrections"]) == 1
    assert len(_records(db)) == 1


def test_the_answer_is_the_dose_record_as_stored_with_its_correction(client, barn, monkeypatch):
    """The row the transaction stored, read inside it: never the version before."""
    db, people = barn
    record_id = _seed(db)
    _switch(monkeypatch, f"audit_context,{KIND}")
    answer = _patch(client, people["groom"], record_id, _edit(), reason=REASON)
    assert answer.status_code == 200, answer.text
    assert answer.json() == _stored(db, record_id)
    assert answer.json()["data"]["dosage"] == "2 g" and len(answer.json()["corrections"]) == 1


def test_a_dose_record_s_collection_gets_its_identity_index_before_the_transaction(client, barn, monkeypatch):
    """As cas_fields makes it without a session: the record's path makes it first, outside the transaction. (The test
    database keeps indexes between tests, so this one starts without it.)"""
    db, people = barn
    record_id = _seed(db)
    _switch(monkeypatch, f"audit_context,{KIND}")
    db.medication_administration_logs.drop_indexes()

    def indexed():
        return any(index.get("unique") and list(index["key"]) == [("id", 1)]
                   for index in db.medication_administration_logs.index_information().values())
    assert not indexed()
    assert _patch(client, people["groom"], record_id, _edit(), reason=REASON).status_code == 200
    assert indexed() and len(_records(db)) == 1


def test_a_failure_is_logged_by_the_dose_module_without_the_error_s_words(client, barn, monkeypatch, caplog):
    db, people = barn
    record_id = _seed(db)
    _switch(monkeypatch, f"audit_context,{KIND}")

    async def write(motor_db, row, *, session=None):
        raise OperationFailure("synthetic secret words", code=2)
    monkeypatch.setattr(records, "write", write)
    with caplog.at_level("ERROR"):
        answered = _answered(lambda: _patch(client, people["groom"], record_id, _edit(), reason=REASON))
    assert answered == (503, dose_corrections.NOT_SAVED)
    lines = [(r.name, r.getMessage()) for r in caplog.records if "correction not" in r.getMessage()]
    assert lines == [("core.dose_corrections", "dose correction not saved (OperationFailure code=2)")]
    assert not any("secret words" in r.getMessage() for r in caplog.records)
