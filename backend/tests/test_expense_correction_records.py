"""FF-43-R004 PR 3f: an expense correction writes its correction record (core/corrections.py), through the real app on
``PATCH /api/feature-modules/expenses/records/{id}`` (routes/backlog.py ``_update_record``), behind
FINANCE_FEATURES=expense_corrections as before.

A record is written only with both ``IDENTITY_FEATURES=audit_context`` and ``correction_record_expense`` on (the lead,
point 5): four combinations. With both on, the expense's change, its record and the backlog's audit row of it are stored
in one transaction, or none is; the audit row is stored under the id the record names, and names the record. The record
copies the correction entry the expense's own history keeps: its fields, their values before and after, and its reason.

Real app and MongoDB, on a replica set."""
from __future__ import annotations

import pytest
from pymongo.errors import OperationFailure

from core import corrections as records
from core import expense_corrections
import test_expense_corrections as base
from test_expense_corrections import BARN, RECORDS, _create, _patch, _stored

barn, on = base.barn, base.on   # the expense tests' own fixtures

KIND = "correction_record_expense"
SWITCHES = [None, "audit_context", KIND, f"audit_context,{KIND}"]
REASON = "Transposed the digits"


def _switch(monkeypatch, value):
    if value is None:
        monkeypatch.delenv("IDENTITY_FEATURES", raising=False)
    else:
        monkeypatch.setenv("IDENTITY_FEATURES", value)


def _both_on(value) -> bool:
    return value is not None and {"audit_context", KIND} <= set(value.split(","))


def _records(db):
    return list(db[records.COLLECTION].find({}, {"_id": 0}))


def _audit_rows(db, record_id, action="record_updated"):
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
    """(status, detail), or (the exception's class, None) when the app raised it through the test client."""
    try:
        answer = send()
    except Exception as error:   # noqa: BLE001
        return type(error).__name__, None
    return answer.status_code, answer.json().get("detail")


@pytest.mark.parametrize("switches", SWITCHES)
def test_an_expense_correction_writes_its_record_only_with_both_switches_on(switches, client, barn, on, monkeypatch):
    db, people = barn
    made = _create(client, people["owner"])
    _switch(monkeypatch, switches)
    given = _sessions_given(monkeypatch)
    answer = _patch(client, people["owner"], made["id"], {**made["data"], "amount": 52}, reason=REASON)
    assert answer.status_code == 200, answer.text
    assert _stored(db, made["id"])["data"]["amount"] == 52
    (row,) = _audit_rows(db, made["id"])
    found = _records(db)
    if not _both_on(switches):
        assert found == [] and "correction_record" not in row["metadata"]
        assert given == [None]   # as before: no session, no transaction
        return
    assert len(given) == 1 and given[0] is not None
    (record,) = found
    assert record["audit_action_id"] == row["id"]
    assert row["metadata"]["correction_record"] == {"id": record["id"], "fields": ["amount"]}
    assert row["metadata"]["correction_reason"] == REASON   # as before


def test_the_record_copies_the_correction_its_own_history_keeps(client, barn, on, monkeypatch):
    db, people = barn
    made = _create(client, people["owner"])
    _switch(monkeypatch, f"audit_context,{KIND}")
    assert _patch(client, people["manager"], made["id"], {**made["data"], "amount": 52},
                  reason=REASON).status_code == 200
    (record,) = _records(db)
    entry = _stored(db, made["id"])["corrections"][-1]
    assert {key: record[key] for key in ("kind", "target", "fields", "before", "after", "reason", "operator",
                                         "authority", "retry_key")} == {
        "kind": "expense", "target": {"resource_type": "expense", "id": made["id"], "barn_id": BARN},
        "fields": entry["fields"], "before": entry["before"], "after": entry["after"], "reason": {"text": REASON},
        "operator": {"user_id": "exp_manager", "role": "barn_manager", "platform_role": None},
        "authority": {"kind": "barn_role", "ref": "barn_manager"}, "retry_key": None}
    assert (entry["fields"], entry["before"], entry["after"]) == (["amount"], {"amount": 25}, {"amount": 52})


def test_a_store_failure_in_the_transaction_leaves_neither_the_change_nor_the_record_nor_the_audit_row(
        client, barn, on, monkeypatch):
    db, people = barn
    made = _create(client, people["owner"])
    _switch(monkeypatch, f"audit_context,{KIND}")
    seen = []

    async def write(motor_db, row, *, session=None):
        stored = await motor_db.expenses.find_one({"id": made["id"]}, session=session)
        seen.append({"in_transaction": bool(getattr(session, "in_transaction", False)),
                     "amount": stored["data"]["amount"]})
        raise OperationFailure("synthetic", code=2)
    monkeypatch.setattr(records, "write", write)
    answered = _answered(lambda: _patch(client, people["owner"], made["id"], {**made["data"], "amount": 52},
                                        reason=REASON))
    assert answered == (503, expense_corrections.NOT_SAVED)
    assert seen == [{"in_transaction": True, "amount": 52}]
    assert _stored(db, made["id"])["data"]["amount"] == 25 and "corrections" not in _stored(db, made["id"])
    assert (_records(db), _audit_rows(db, made["id"])) == ([], [])


def test_an_audit_row_the_store_refuses_undoes_the_correction_with_its_record(client, barn, on, monkeypatch):
    """The backlog's audit row is in the same transaction (point 1): a correction is never stored without it."""
    db, people = barn
    made = _create(client, people["owner"])
    _switch(monkeypatch, f"audit_context,{KIND}")
    from motor.motor_asyncio import AsyncIOMotorCollection
    real = AsyncIOMotorCollection.insert_one

    async def refuse_audit(self, document, *args, **kwargs):
        if self.name == "backlog_audit_events" and kwargs.get("session") is not None:
            raise OperationFailure("synthetic audit store failure", code=2)
        return await real(self, document, *args, **kwargs)
    monkeypatch.setattr(AsyncIOMotorCollection, "insert_one", refuse_audit)
    answered = _answered(lambda: _patch(client, people["owner"], made["id"], {**made["data"], "amount": 52},
                                        reason=REASON))
    assert answered == (503, expense_corrections.NOT_SAVED)
    assert _stored(db, made["id"])["data"]["amount"] == 25
    assert (_records(db), _audit_rows(db, made["id"])) == ([], [])


def test_a_commit_whose_answer_was_lost_is_answered_as_unconfirmed(client, barn, on, monkeypatch):
    db, people = barn
    made = _create(client, people["owner"])
    _switch(monkeypatch, f"audit_context,{KIND}")
    from motor.motor_asyncio import AsyncIOMotorClientSession

    async def commit(_session):
        error = OperationFailure("synthetic: the commit's answer was lost", code=91)
        error._add_error_label("UnknownTransactionCommitResult")
        raise error
    monkeypatch.setattr(AsyncIOMotorClientSession, "commit_transaction", commit)
    answered = _answered(lambda: _patch(client, people["owner"], made["id"], {**made["data"], "amount": 52},
                                        reason=REASON))
    assert answered == (503, expense_corrections.UNCONFIRMED)


def test_a_correction_of_a_version_the_person_did_not_see_is_refused_with_no_record(client, barn, on, monkeypatch):
    db, people = barn
    made = _create(client, people["owner"])
    _switch(monkeypatch, f"audit_context,{KIND}")
    stale = _patch(client, people["owner"], made["id"], {**made["data"], "amount": 52}, reason=REASON,
                   seen="2000-01-01T00:00:00+00:00")
    assert stale.status_code == 409
    assert _stored(db, made["id"])["data"]["amount"] == 25 and _records(db) == []


def test_a_change_that_changes_nothing_writes_no_record(client, barn, on, monkeypatch):
    db, people = barn
    made = _create(client, people["owner"])
    _switch(monkeypatch, f"audit_context,{KIND}")
    assert _patch(client, people["owner"], made["id"], dict(made["data"]), reason=REASON).status_code == 200
    assert _records(db) == []


def test_an_expense_written_while_the_expense_switch_is_off_writes_no_record(client, barn, monkeypatch):
    """FINANCE_FEATURES=expense_corrections off: an expense change is no correction, so nothing is recorded."""
    db, people = barn
    made = _create(client, people["owner"])
    _switch(monkeypatch, f"audit_context,{KIND}")
    assert _patch(client, people["owner"], made["id"], {**made["data"], "amount": 52}).status_code == 200
    assert _records(db) == []


def test_archiving_an_expense_writes_no_record(client, barn, on, monkeypatch):
    """Its own history doesn't count an archive as a correction (no entry in ``corrections``), so neither does its
    record (point 2 of the 3f questions)."""
    db, people = barn
    made = _create(client, people["owner"])
    _switch(monkeypatch, f"audit_context,{KIND}")
    seen = _stored(db, made["id"])["updated_at"]
    archived = client.request("DELETE", f"{RECORDS}/{made['id']}", headers=people["owner"],
                              json={"reason": "Entered twice", "seen_updated_at": seen})
    assert archived.status_code == 200, archived.text
    assert _stored(db, made["id"])["archived_at"] and _records(db) == []


def test_a_resend_after_a_lost_commit_answer_is_refused_in_words_that_say_to_reload(client, barn, on, monkeypatch):
    """No retry key (point 4): the version check refuses a second write. The first was saved, so the refusal tells the
    person to reload and look, never that nothing happened, and no second record is written."""
    db, people = barn
    made = _create(client, people["owner"])
    _switch(monkeypatch, f"audit_context,{KIND}")
    seen = _stored(db, made["id"])["updated_at"]
    _commit_then_lose_the_answer(monkeypatch)
    first = _answered(lambda: _patch(client, people["owner"], made["id"], {**made["data"], "amount": 52},
                                     reason=REASON, seen=seen))
    assert first == (503, expense_corrections.UNCONFIRMED)
    again = _answered(lambda: _patch(client, people["owner"], made["id"], {**made["data"], "amount": 52},
                                     reason=REASON, seen=seen))
    assert again == (409, "This expense changed since you opened it. Reload and correct the current version.")
    assert _stored(db, made["id"])["data"]["amount"] == 52 and len(_records(db)) == 1


def test_the_answer_is_the_expense_as_stored_with_its_correction(client, barn, on, monkeypatch):
    """The row the transaction stored, read inside it: never the version before."""
    db, people = barn
    made = _create(client, people["owner"])
    _switch(monkeypatch, f"audit_context,{KIND}")
    answer = _patch(client, people["owner"], made["id"], {**made["data"], "amount": 52}, reason=REASON)
    assert answer.status_code == 200, answer.text
    assert answer.json() == _stored(db, made["id"])
    assert answer.json()["data"]["amount"] == 52 and len(answer.json()["corrections"]) == 1


def test_the_audit_row_names_the_expense_as_stored_after_the_correction(client, barn, on, monkeypatch):
    db, people = barn
    made = _create(client, people["owner"])
    _switch(monkeypatch, f"audit_context,{KIND}")
    assert _patch(client, people["owner"], made["id"], {**made["data"], "amount": 52},
                  reason=REASON).status_code == 200
    (row,) = _audit_rows(db, made["id"])
    stored = _stored(db, made["id"])
    assert (row["before"]["data"]["amount"], row["after"]["data"]["amount"]) == (25, 52)
    assert row["after"]["corrections"] == stored["corrections"]


def test_a_second_correction_s_record_copies_the_second_entry(client, barn, on, monkeypatch):
    db, people = barn
    made = _create(client, people["owner"])
    _switch(monkeypatch, f"audit_context,{KIND}")
    assert _patch(client, people["owner"], made["id"], {**made["data"], "amount": 52},
                  reason=REASON).status_code == 200
    second = _patch(client, people["owner"], made["id"], {**made["data"], "amount": 53}, reason="Still one out")
    assert second.status_code == 200, second.text
    found = sorted(_records(db), key=lambda record: record["at"])
    assert [(record["before"], record["after"], record["reason"]["text"]) for record in found] == [
        ({"amount": 25}, {"amount": 52}, REASON), ({"amount": 52}, {"amount": 53}, "Still one out")]


def test_a_failure_is_logged_by_the_expense_module_without_the_error_s_words(client, barn, on, monkeypatch, caplog):
    db, people = barn
    made = _create(client, people["owner"])
    _switch(monkeypatch, f"audit_context,{KIND}")

    async def write(motor_db, row, *, session=None):
        raise OperationFailure("synthetic secret words", code=2)
    monkeypatch.setattr(records, "write", write)
    with caplog.at_level("ERROR"):
        answered = _answered(lambda: _patch(client, people["owner"], made["id"], {**made["data"], "amount": 52},
                                            reason=REASON))
    assert answered == (503, expense_corrections.NOT_SAVED)
    lines = [(r.name, r.getMessage()) for r in caplog.records if "correction not" in r.getMessage()]
    assert lines == [("core.expense_corrections", "expense correction not saved (OperationFailure code=2)")]
    assert not any("secret words" in r.getMessage() for r in caplog.records)
