"""FF-43-R004 PR 3e: support's correction of an account's date of birth writes its correction record
(core/corrections.py), on ``POST /api/admin/identity/birthdate-corrections/{user_id}`` (routes/birthdate_corrections.py
``correct_birthdate``), behind IDENTITY_FEATURES=birthdate_required as before.

A record is written only with both ``audit_context`` and ``correction_record_birthdate`` on (the lead, point 5): four
combinations. With both on, the account's change and its record are stored in one transaction, or neither is; the
coming-of-age step still runs after it, as before. Both ``required_action`` rows name the record (``context.after``)
under the action id the record carries, and still name the account's fields (``context.before``). The record keeps
field names only (no date), the reason, who acted and support's platform role.

Real MongoDB on a replica set, the real route behind the real request middleware, with the audit rows in the test's
own database (as tests/test_birthdate_correction_audit_context.py runs it)."""
from __future__ import annotations

import pytest
from pymongo.errors import OperationFailure

from core import audit
from core import birthdate_corrections as dates
from core import corrections as records
from test_birthdate_correction_audit_context import frozen  # noqa: F401  (autouse: today is fixed)
from test_birthdate_correction_audit_context import SUPPORT, _call
from test_birthdate_corrections import NOTE, REASON, _seed
from test_care_editor_recovery import run_db

ON = "birthdate_required,audit_context,correction_record_birthdate"
SWITCHES = ["birthdate_required", "birthdate_required,audit_context", "birthdate_required,correction_record_birthdate",
            ON]
OLDER = {"birthdate": "2018-08-15", "reason": REASON}   # still under 13: no evidence note, no coming of age
TO_ADULT = {"birthdate": "1979-08-15", "reason": REASON, "evidence_note": NOTE}
# Under 13 to an older under-13 date: the date changes, the band doesn't, and the age basis is set from the date.
OLDER_FIELDS = ["birthdate", "minor_status_basis"]
CONTENT = ("fields", "before", "after", "reason", "operator", "authority")


def _switch(monkeypatch, value):
    monkeypatch.setenv("IDENTITY_FEATURES", value)


def _both_on(value) -> bool:
    return {"audit_context", "correction_record_birthdate"} <= set(value.split(","))


def _answered(answer):
    """(status, detail), or (the exception's class, None) when the app raised it through the in-process client."""
    if isinstance(answer, Exception):
        return type(answer).__name__, None
    return answer.status_code, answer.json().get("detail")


def _correct(monkeypatch, body, *, prepare=None):
    """Seed, optionally change the seed, correct kid-1 as support; what was answered and stored afterwards."""
    out = {}

    async def check(db):
        await _seed(db)
        if prepare:
            await prepare(db)
        try:
            out["answer"] = await _call(db, monkeypatch, body)
        except Exception as error:   # noqa: BLE001  (an app error the in-process client raises in the test)
            out["answer"] = error
        out["user"] = await db.users.find_one({"id": "kid-1"}, {"_id": 0})
        out["records"] = await db[records.COLLECTION].find({}, {"_id": 0}).to_list(None)
        rows = await db.audit_log.find({"action": {"$in": [dates.AUDIT_ACTION + ".intent", dates.AUDIT_ACTION]}}
                                       ).to_list(None)
        out["rows"] = {row["metadata"]["phase"]: row for row in rows}
        out["notices"] = await db.notifications.count_documents({})
        out["links"] = await db.guardian_links.find({}, {"_id": 0, "id": 1, "status": 1}).to_list(None)
    run_db(check)
    return out


def _spy(monkeypatch, name):
    calls = []
    real = getattr(dates, name)

    async def spy(*args, **kwargs):
        calls.append(kwargs)
        return await real(*args, **kwargs)
    monkeypatch.setattr(dates, name, spy)
    return calls


def _failing_write(error, seen):
    async def write(db, row, *, session=None):
        seen.append({"in_transaction": bool(getattr(session, "in_transaction", False)),
                     "user": await db.users.find_one({"id": row["target"]["id"]}, {"_id": 0}, session=session)})
        raise error
    return write


def _commit_answer_lost(monkeypatch):
    """The commit raises as the driver does when its answer is lost (Motor 3.3.1 raises it at once)."""
    from motor.motor_asyncio import AsyncIOMotorClientSession

    async def commit(_session):
        error = OperationFailure("synthetic: the commit's answer was lost", code=91)
        error._add_error_label("UnknownTransactionCommitResult")
        raise error
    monkeypatch.setattr(AsyncIOMotorClientSession, "commit_transaction", commit)


def _account_reference(fields):
    return {"resource_type": "user", "id": "kid-1", "fields": fields}


@pytest.mark.parametrize("switches", SWITCHES)
def test_a_correction_writes_its_record_only_with_both_switches_on(switches, monkeypatch):
    _switch(monkeypatch, switches)
    together = _spy(monkeypatch, "apply_with_record")
    out = _correct(monkeypatch, OLDER)
    assert _answered(out["answer"])[0] == 200, out["answer"].text
    assert out["user"]["birthdate"] == "2018-08-15"
    rows = out["rows"]
    assert set(rows) == {"intent", "outcome"} and rows["outcome"]["outcome"] == "success"
    action_id = rows["intent"]["metadata"]["action_id"]
    if not _both_on(switches):
        # As before: the plain update, no record, the audit's own action id, and the rows' context as PR 1 wrote it.
        assert (out["records"], together) == ([], [])
        assert rows["intent"]["_id"] != f"{action_id}:intent"
        if "audit_context" in switches:
            assert rows["intent"]["context"]["after"] == _account_reference(OLDER_FIELDS)
        else:
            assert ["context" in row for row in rows.values()] == [False, False]
        return
    assert len(together) == 1
    (record,) = out["records"]
    assert record["audit_action_id"] == action_id == rows["outcome"]["metadata"]["action_id"]
    assert rows["intent"]["_id"] == f"{action_id}:intent"
    for row in rows.values():
        assert row["context"]["after"] == {"resource_type": "correction_record", "id": record["id"],
                                           "fields": OLDER_FIELDS}
        assert row["context"]["before"] == _account_reference(OLDER_FIELDS)
        assert row["context"]["authority"] == {"kind": "platform_role", "ref": "support_admin"}
        assert row["context"]["reason"] == {"text": REASON}


def test_the_record_names_the_account_its_fields_the_reason_and_who_acted_and_no_date(monkeypatch):
    _switch(monkeypatch, ON)
    out = _correct(monkeypatch, OLDER)
    assert _answered(out["answer"])[0] == 200
    (record,) = out["records"]
    assert {key: record[key] for key in ("kind", "target", *CONTENT, "retry_key")} == {
        "kind": "birthdate", "target": {"resource_type": "user", "id": "kid-1", "barn_id": "barn-1"},
        "fields": OLDER_FIELDS, "before": None, "after": None, "reason": {"text": REASON},
        "operator": {"user_id": "pa-1", "role": "admin", "platform_role": "support_admin"},
        "authority": {"kind": "platform_role", "ref": "support_admin"}, "retry_key": None}
    content = repr({key: record[key] for key in CONTENT})
    assert "2018-08-15" not in content and "2019-08-15" not in content


def test_a_move_to_adult_writes_its_record_and_the_coming_of_age_step_still_follows(monkeypatch):
    _switch(monkeypatch, ON)
    out = _correct(monkeypatch, TO_ADULT)
    assert _answered(out["answer"])[0] == 200, out["answer"].text
    assert [record["fields"] for record in out["records"]] == [["birthdate", "minor_status"]]
    # The step ran after the stored correction, as before; since 21 Dec 2026 (#1672) the guardian's link stays.
    assert {link["id"]: link["status"] for link in out["links"]}["gl-1"] == "active"
    assert out["answer"].json()["adulthood_step"] is not None


def test_a_store_failure_in_the_transaction_leaves_neither_the_change_nor_the_record(monkeypatch):
    _switch(monkeypatch, ON)
    seen = []
    monkeypatch.setattr(records, "write", _failing_write(OperationFailure("synthetic", code=2), seen))
    out = _correct(monkeypatch, OLDER)
    assert _answered(out["answer"]) == (503, dates.NOT_SAVED)
    # The change was made inside the transaction, before the record failed, and is gone with it.
    assert [(s["in_transaction"], s["user"]["birthdate"]) for s in seen] == [(True, "2018-08-15")]
    assert out["user"]["birthdate"] == "2019-08-15" and out["records"] == []
    outcome = out["rows"]["outcome"]
    assert (outcome["outcome"], outcome["metadata"]["external_started_at"]) == ("failed", None)
    assert out["notices"] == 0   # no one is told of a correction that wasn't saved


def test_a_commit_whose_answer_was_lost_is_answered_and_audited_as_uncertain(monkeypatch):
    _switch(monkeypatch, ON)
    _commit_answer_lost(monkeypatch)
    out = _correct(monkeypatch, OLDER)
    assert _answered(out["answer"]) == (503, dates.UNCONFIRMED)
    outcome = out["rows"]["outcome"]
    assert outcome["outcome"] == "uncertain" and outcome["metadata"]["external_started_at"]


@pytest.mark.parametrize("switches", SWITCHES[:3])
def test_with_a_switch_off_a_store_failure_is_as_before(switches, monkeypatch):
    _switch(monkeypatch, switches)

    async def fails(*_args, **_kwargs):
        raise OperationFailure("synthetic", code=2)
    monkeypatch.setattr(dates, "apply", fails)
    out = _correct(monkeypatch, OLDER)
    # Raised through the route, as before: a server error, and an outcome the store may or may not have applied.
    assert _answered(out["answer"]) == ("OperationFailure", None)
    outcome = out["rows"]["outcome"]
    assert outcome["outcome"] == "uncertain" and outcome["metadata"]["external_started_at"]


def test_an_account_changed_meanwhile_is_refused_with_no_record(monkeypatch):
    _switch(monkeypatch, ON)
    real = dates.refuse_linked_caller

    async def changed_meanwhile(db, caller, profile_ids):
        await real(db, caller, profile_ids)
        await db.users.update_one({"id": "kid-1"}, {"$set": {"minor_status": "minor_13_to_17"}})
    monkeypatch.setattr(dates, "refuse_linked_caller", changed_meanwhile)
    out = _correct(monkeypatch, OLDER)
    assert _answered(out["answer"])[0] == 409
    assert out["user"]["birthdate"] == "2019-08-15" and out["records"] == []
    assert out["rows"]["outcome"]["outcome"] == "refused"


def test_a_record_that_cant_be_completed_refuses_the_correction_before_its_audit_row(monkeypatch):
    _switch(monkeypatch, ON)

    async def barn_not_text(db):
        await db.users.update_one({"id": "kid-1"}, {"$set": {"barn_id": 7}})
    out = _correct(monkeypatch, OLDER, prepare=barn_not_text)
    answered = _answered(out["answer"])
    assert (answered[0], (answered[1] or {}).get("code")) == (503, "correction_record_invalid")
    assert out["user"]["birthdate"] == "2019-08-15"
    assert (out["records"], out["rows"]) == ([], {})


def test_the_audit_rows_still_validate_with_the_record_named(monkeypatch):
    _switch(monkeypatch, ON)
    out = _correct(monkeypatch, OLDER)
    for row in out["rows"].values():
        assert "context_invalid" not in row
        given = {part: row["context"][part] for part in ("authority", "reason", "before", "after")}
        assert audit.context_problem(given, SUPPORT) is None


def test_an_account_with_no_barn_of_its_own_is_corrected_with_a_record_naming_no_barn(monkeypatch):
    """The app reads a blank barn_id on an account as none (core/barn_joining.py, core/onboarding_progress.py)."""
    _switch(monkeypatch, ON)

    async def blank_barn(db):
        await db.users.update_one({"id": "kid-1"}, {"$set": {"barn_id": " "}})
    out = _correct(monkeypatch, OLDER, prepare=blank_barn)
    assert _answered(out["answer"])[0] == 200, _answered(out["answer"])
    assert [record["target"] for record in out["records"]] == [
        {"resource_type": "user", "id": "kid-1", "barn_id": None}]


def test_a_profile_the_coming_of_age_step_cant_finish_leaves_the_correction_and_its_record_stored(monkeypatch):
    _switch(monkeypatch, ON)

    async def unfinished(_db, _target, **_kwargs):
        return [{"student_profile_id": "stu-1", "error": "RuntimeError"}]
    monkeypatch.setattr(dates, "come_of_age", unfinished)
    out = _correct(monkeypatch, TO_ADULT)
    assert _answered(out["answer"])[0] == 200
    assert out["user"]["birthdate"] == "1979-08-15" and len(out["records"]) == 1
    assert out["rows"]["outcome"]["outcome"] == "uncertain"


def test_a_write_conflict_then_an_account_changed_meanwhile_is_refused_with_no_record(monkeypatch):
    """The first try meets another write (a transient error, tried again by the driver); by the second the account has
    changed, so its guarded update matches nothing: refused, nothing stored."""
    _switch(monkeypatch, ON)
    real = records.write
    tries = []

    async def conflicted_once(db, row, *, session=None):
        tries.append(1)
        if len(tries) == 1:
            await db.users.update_one({"id": "kid-1"}, {"$set": {"minor_status": "minor_13_to_17"}})   # outside it
            error = OperationFailure("synthetic write conflict", code=112)
            error._add_error_label("TransientTransactionError")
            raise error
        return await real(db, row, session=session)
    monkeypatch.setattr(records, "write", conflicted_once)
    out = _correct(monkeypatch, OLDER)
    assert _answered(out["answer"])[0] == 409
    assert tries == [1]   # the second try's update matched nothing, so it wrote no record
    assert out["user"]["birthdate"] == "2019-08-15" and out["records"] == []
    assert out["rows"]["outcome"]["outcome"] == "refused"


def test_a_failure_is_logged_by_its_own_kind_s_module_without_the_error_s_words(monkeypatch, caplog):
    _switch(monkeypatch, ON)
    monkeypatch.setattr(records, "write", _failing_write(OperationFailure("synthetic secret words", code=2), []))
    with caplog.at_level("ERROR"):
        _correct(monkeypatch, OLDER)
    lines = [(r.name, r.getMessage()) for r in caplog.records if "correction not" in r.getMessage()]
    assert lines == [("core.birthdate_corrections", "date of birth correction not saved (OperationFailure code=2)")]
