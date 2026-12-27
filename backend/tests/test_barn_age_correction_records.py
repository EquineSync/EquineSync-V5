"""FF-43-R004 PR 3d: a correction of a rider's age writes its correction record (core/corrections.py), on both routes.

- The barn's route, ``PUT /api/riders/{rider_id}/age`` (routes/care.py ``set_rider_age``): a correction (the rider
  already has an age on record) by barn owners, managers, admins and program trainers.
- Support's rider route, ``POST /api/admin/identity/birthdate-corrections/riders/{rider_id}``
  (routes/birthdate_corrections.py ``correct_rider_birthdate``), recorded as ``barn_age`` by its target (the owner's
  answer 6, #1672).

A record is written only with both ``IDENTITY_FEATURES=audit_context`` and ``correction_record_barn_age`` on (the lead,
point 5): four combinations each. With both on, the rider's change and its record are stored in one transaction, or
neither is, and the ``required_action`` audit rows name the record (``context.after``) under the action id the record
names. The record keeps field names only (no age or date), the reason and who acted, and the authority: a barn role,
the trainer-client link a trainer reaches the rider through (owner's answer 5), or support's platform role.

Real MongoDB on a replica set. The barn's route runs in the real app with real audit rows; support's route runs on its
own database with the audit writers captured, as tests/test_support_rider_age_corrections.py does."""
from __future__ import annotations

import pytest
from pymongo.errors import OperationFailure

from core import audit
from core import barn_age_corrections as rider_ages
from core import corrections as records
from core import trainer_clients
from test_barn_age_corrections import _notices_settle  # noqa: F401  (autouse: every notice task ends in its test)
from test_barn_age_corrections import REASON, _as, _born, _put, _told, _world
from test_birthdate_corrections import PA
from test_c103_minor_owner_writes import BARN
from test_care_editor_recovery import run_db
from test_support_rider_age_corrections import _call
from test_support_rider_age_corrections import _seed as _support_seed

ON = "audit_context,correction_record_barn_age"
SWITCHES = [None, "audit_context", "correction_record_barn_age", ON]


def _switch(monkeypatch, value):
    if value is None:
        monkeypatch.delenv("IDENTITY_FEATURES", raising=False)
    else:
        monkeypatch.setenv("IDENTITY_FEATURES", value)


def _both_on(value) -> bool:
    return value is not None and {"audit_context", "correction_record_barn_age"} <= set(value.split(","))


def _records(db):
    return list(db[records.COLLECTION].find({}, {"_id": 0}))


def _phases(db, rider_id, action=rider_ages.AUDIT_ACTION):
    """The barn route's intent and outcome rows, by phase, with their stored _id."""
    rows = db.audit_log.find({"resource_id": rider_id, "action": {"$in": [action + ".intent", action]}})
    return {row["metadata"]["phase"]: row for row in rows}


def _spy(monkeypatch, name):
    """Calls of rider_ages.<name>, each as its keyword arguments, still running the real one."""
    calls = []
    real = getattr(rider_ages, name)

    async def spy(*args, **kwargs):
        calls.append(kwargs)
        return await real(*args, **kwargs)
    monkeypatch.setattr(rider_ages, name, spy)
    return calls


def _failing_write(error, seen):
    """corrections.write raising ``error`` inside the transaction, after reading what the transaction holds."""
    async def write(db, row, *, session=None):
        seen.append({"in_transaction": bool(getattr(session, "in_transaction", False)),
                     "rider": await db.riders.find_one({"id": row["target"]["id"]}, {"_id": 0}, session=session)})
        raise error
    return write


def _answered(send):
    """(status, detail) of the app's answer, or (the exception's class, None) when the app raised it: the test client
    raises a server error in the test, so a test reads it through its own assertion."""
    try:
        answer = send()
    except Exception as error:   # noqa: BLE001
        return type(error).__name__, None
    return answer.status_code, answer.json().get("detail")


def _lost_commit():
    error = OperationFailure("synthetic: the commit's answer was lost", code=91)
    error._add_error_label("UnknownTransactionCommitResult")
    return error


def _commit_answer_lost(monkeypatch):
    """The transaction's commit raises as the driver does when its answer is lost. Motor 3.3.1's with_transaction
    commits as its transaction block ends and raises that error at once; the session's end then aborts the
    transaction, so nothing is stored here, but the route can't know that."""
    from motor.motor_asyncio import AsyncIOMotorClientSession

    async def commit(_session):
        raise _lost_commit()
    monkeypatch.setattr(AsyncIOMotorClientSession, "commit_transaction", commit)


# --- the barn's route -------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("switches", SWITCHES)
def test_a_barn_correction_writes_its_record_only_with_both_switches_on(switches, client, isolated_app_database,
                                                                        monkeypatch):
    db = isolated_app_database
    _world(db, client)
    _switch(monkeypatch, switches)
    together = _spy(monkeypatch, "apply_with_record")
    done = _put(client, "rider-adult", age=41, reason=REASON)
    assert done.status_code == 200, done.text
    assert db.riders.find_one({"id": "rider-adult"})["age"] == 41
    rows = _phases(db, "rider-adult")
    assert set(rows) == {"intent", "outcome"} and rows["outcome"]["outcome"] == "success"
    action_id = rows["intent"]["metadata"]["action_id"]
    found = _records(db)
    if not _both_on(switches):
        # As before: the plain update, no record, no authority on the rows, and the audit's own action id.
        assert (found, together) == ([], [])
        assert [row.get("context", {}).get("authority") for row in rows.values()] == [None, None]
        assert rows["intent"]["_id"] != f"{action_id}:intent"
        return
    assert len(together) == 1
    (record,) = found
    assert record["audit_action_id"] == action_id == rows["outcome"]["metadata"]["action_id"]
    assert rows["intent"]["_id"] == f"{action_id}:intent"
    named = {"resource_type": "correction_record", "id": record["id"], "fields": ["age"]}
    for row in rows.values():
        assert row["context"]["authority"] == {"kind": "barn_role", "ref": "barn_manager"}
        assert row["context"]["after"] == named


def test_the_record_names_the_rider_the_reason_who_acted_and_no_age(client, isolated_app_database, monkeypatch):
    db = isolated_app_database
    _world(db, client)
    _switch(monkeypatch, ON)
    assert _put(client, "rider-adult", age=41, reason=REASON).status_code == 200
    (record,) = _records(db)
    assert {key: record[key] for key in ("kind", "target", "fields", "before", "after", "reason", "operator",
                                         "authority", "retry_key")} == {
        "kind": "barn_age", "target": {"resource_type": "rider", "id": "rider-adult", "barn_id": BARN},
        "fields": ["age"], "before": None, "after": None, "reason": {"text": REASON},
        "operator": {"user_id": "manager", "role": "barn_manager", "platform_role": None},
        "authority": {"kind": "barn_role", "ref": "barn_manager"}, "retry_key": None}
    content = {key: record[key] for key in ("fields", "before", "after", "reason", "operator", "authority")}
    assert not {"40", "41"} & set(repr(content).replace("'", " ").replace(",", " ").split())


def test_the_fields_are_those_whose_value_changes_and_a_minors_guardians_are_still_told(client, isolated_app_database,
                                                                                        monkeypatch):
    db = isolated_app_database
    _world(db, client)
    _switch(monkeypatch, ON)
    # An adult with a paying account corrected to 16: the age, the band and the account link change; no date is set.
    assert _put(client, "rider-adult", age=16, reason=REASON).status_code == 200
    # A minor's date corrected within the band: the date alone (the band stays 13 to 17, and there is no age).
    assert _put(client, "rider-minor", birthdate=_born(14), reason=REASON).status_code == 200
    fields = {record["target"]["id"]: record["fields"] for record in _records(db)}
    assert fields == {"rider-adult": ["age", "minor_status", "account_user_id"], "rider-minor": ["birthdate"]}
    assert len(_told(db, "guardian", expect=1)) == 1


def test_a_correction_that_changes_no_age_field_writes_no_record_and_names_who_acted(client, isolated_app_database,
                                                                                     monkeypatch):
    db = isolated_app_database
    _world(db, client)
    _switch(monkeypatch, ON)
    together = _spy(monkeypatch, "apply_with_record")
    assert _put(client, "rider-adult", age=40, reason=REASON).status_code == 200
    assert (_records(db), together) == ([], [])
    rows = _phases(db, "rider-adult")
    assert set(rows) == {"intent", "outcome"} and rows["outcome"]["outcome"] == "success"
    for row in rows.values():
        assert row["context"]["authority"] == {"kind": "barn_role", "ref": "barn_manager"}
        assert "after" not in row["context"]


def test_a_first_recording_writes_no_record_and_its_audit_row_is_as_before(client, isolated_app_database, monkeypatch):
    db = isolated_app_database
    _world(db, client)
    _switch(monkeypatch, ON)
    assert _put(client, "rider-noage", age=30).status_code == 200
    assert _records(db) == []
    rows = list(db.audit_log.find({"resource_id": "rider-noage"}, {"_id": 0}))
    assert [row["action"] for row in rows] == ["rider.age_recorded"]
    assert "authority" not in rows[0].get("context", {})


def test_a_trainer_named_on_the_rider_is_recorded_by_their_barn_role(client, isolated_app_database, monkeypatch):
    db = isolated_app_database
    _world(db, client)
    _switch(monkeypatch, ON)
    done = _put(client, "rider-child", headers=_as("trainer_a"), birthdate=_born(9), reason=REASON)
    assert done.status_code == 200, done.text
    (record,) = _records(db)
    assert record["authority"] == {"kind": "barn_role", "ref": "trainer"}
    assert record["operator"] == {"user_id": "trainer_a", "role": "trainer", "platform_role": None}


def test_a_trainer_named_on_the_rider_and_linked_to_it_is_recorded_by_their_barn_role(client, isolated_app_database,
                                                                                      monkeypatch):
    db = isolated_app_database
    _world(db, client)
    _switch(monkeypatch, ON)
    db.riders.update_one({"id": "rider-adult"}, {"$set": {"trainer_id": "trainer_b"}})
    db[trainer_clients.LINKS].insert_one(_link("d-this-link", "trainer_b"))
    assert _put(client, "rider-adult", headers=_as("trainer_b"), age=41, reason=REASON).status_code == 200
    (record,) = _records(db)
    assert record["authority"] == {"kind": "barn_role", "ref": "trainer"}


def _link(link_id, trainer, client_id="adult", *, barn=BARN, state=trainer_clients.ACTIVE, live=True):
    return {"id": link_id, "barn_id": barn, "trainer_user_id": trainer, "client_user_id": client_id, "state": state,
            "live": live}


def test_a_trainer_reaching_the_rider_through_a_link_is_recorded_by_that_link(client, isolated_app_database,
                                                                              monkeypatch):
    db = isolated_app_database
    _world(db, client)
    _switch(monkeypatch, ON)
    # Ids in order, so a lookup missing any one condition would name an earlier link than the one that counts, and
    # of two that count the first by id is named.
    db[trainer_clients.LINKS].insert_many([
        _link("0-other-client", "trainer_b", "guardian"),
        _link("a-invited", "trainer_b", state=trainer_clients.INVITED),
        _link("a-not-live", "trainer_b", live=False),
        _link("b-other-trainer", "trainer_a"),
        _link("c-other-barn", "trainer_b", barn="barn_c103_b"),
        _link("d-this-link", "trainer_b"),
        _link("e-later-link", "trainer_b"),
    ])
    done = _put(client, "rider-adult", headers=_as("trainer_b"), age=41, reason=REASON)
    assert done.status_code == 200, done.text
    (record,) = _records(db)
    assert record["authority"] == {"kind": "trainer_link", "ref": "d-this-link"}
    assert _phases(db, "rider-adult")["intent"]["context"]["authority"] == record["authority"]


@pytest.mark.parametrize("switches", SWITCHES)
def test_a_trainer_whose_link_ended_after_the_check_is_refused_before_anything_is_written(switches, client,
                                                                                          isolated_app_database,
                                                                                          monkeypatch):
    db = isolated_app_database
    _world(db, client)
    _switch(monkeypatch, switches)

    async def passed(_db, _user, _rider):
        return True   # the check passed, then the link ended: none is found when the record names it
    monkeypatch.setattr(rider_ages, "trainer_may_correct", passed)
    answered = _answered(lambda: _put(client, "rider-adult", headers=_as("trainer_b"), age=41, reason=REASON))
    if not _both_on(switches):
        # As before: the check passed, so the correction is made; the authority is never looked up.
        assert answered[0] == 200 and db.riders.find_one({"id": "rider-adult"})["age"] == 41
        assert _records(db) == []
        return
    assert answered == (403, rider_ages.TRAINER_REFUSED)
    assert db.riders.find_one({"id": "rider-adult"})["age"] == 40
    assert (_records(db), _phases(db, "rider-adult")) == ([], {})


def test_a_record_that_cant_be_completed_refuses_the_correction_before_its_audit_row(client, isolated_app_database,
                                                                                     monkeypatch):
    db = isolated_app_database
    _world(db, client)
    _switch(monkeypatch, ON)
    link = _link("unused", "trainer_b")
    del link["id"]   # a link with no id can't be named as the trainer's authority
    db[trainer_clients.LINKS].insert_one(link)
    refused = _put(client, "rider-adult", headers=_as("trainer_b"), age=41, reason=REASON)
    assert (refused.status_code, refused.json()["detail"]["code"]) == (503, "correction_record_invalid")
    assert db.riders.find_one({"id": "rider-adult"})["age"] == 40
    assert (_records(db), _phases(db, "rider-adult")) == ([], {})


def test_a_store_failure_in_the_transaction_leaves_neither_the_change_nor_the_record(client, isolated_app_database,
                                                                                     monkeypatch):
    db = isolated_app_database
    _world(db, client)
    _switch(monkeypatch, ON)
    seen = []
    monkeypatch.setattr(records, "write", _failing_write(OperationFailure("synthetic", code=2), seen))
    assert _answered(lambda: _put(client, "rider-adult", age=41, reason=REASON)) == (503, rider_ages.NOT_SAVED)
    # The change was made inside the transaction, before the record failed, and is gone with it.
    assert [(s["in_transaction"], s["rider"]["age"]) for s in seen] == [(True, 41)]
    assert db.riders.find_one({"id": "rider-adult"})["age"] == 40
    assert db[records.COLLECTION].count_documents({}) == 0
    outcome = _phases(db, "rider-adult")["outcome"]
    assert (outcome["outcome"], outcome["metadata"]["external_started_at"]) == ("failed", None)


def test_a_commit_whose_answer_was_lost_is_answered_and_audited_as_uncertain(client, isolated_app_database,
                                                                             monkeypatch):
    db = isolated_app_database
    _world(db, client)
    _switch(monkeypatch, ON)
    _commit_answer_lost(monkeypatch)
    assert _answered(lambda: _put(client, "rider-adult", age=41, reason=REASON)) == (503, rider_ages.UNCONFIRMED)
    outcome = _phases(db, "rider-adult")["outcome"]
    assert outcome["outcome"] == "uncertain" and outcome["metadata"]["external_started_at"]


def test_a_rider_changed_meanwhile_is_refused_with_no_record(client, isolated_app_database, monkeypatch):
    db = isolated_app_database
    _world(db, client)
    _switch(monkeypatch, ON)
    real = rider_ages.write_guard
    monkeypatch.setattr(rider_ages, "write_guard", lambda rider, scope: {**real(rider, scope), "changed": True})
    refused = _put(client, "rider-adult", age=41, reason=REASON)
    assert refused.status_code == 409
    assert db.riders.find_one({"id": "rider-adult"})["age"] == 40
    assert _records(db) == []
    assert _phases(db, "rider-adult")["outcome"]["outcome"] == "refused"


# --- support's rider route --------------------------------------------------------------------------------------------

@pytest.fixture
def support_rows(monkeypatch):
    """The audit writers' calls on support's route, each as its keyword arguments (its database is its own)."""
    rows = []

    async def capture(**kwargs):
        rows.append(kwargs)
        return "row"
    monkeypatch.setattr("core.audit.record", capture)
    monkeypatch.setattr("core.audit.record_required", capture)
    monkeypatch.setattr("core.audit.record_denial", lambda *a, **k: None)
    from core import minor_sender_policy
    monkeypatch.setattr(minor_sender_policy, "in_effect", lambda: False)
    return rows


def _support_phase(rows, phase):
    return next(row for row in rows if row["action"].startswith(rider_ages.SUPPORT_AUDIT_ACTION)
                and (row.get("metadata") or {}).get("phase") == phase)


def _support_answered(out):
    """(status, detail) of support's answer, or (the exception's class, None) when the app raised it."""
    answer = out["answer"]
    if isinstance(answer, Exception):
        return type(answer).__name__, None
    return answer.status_code, answer.json().get("detail")


def _support(body, *, prepare=None):
    """Seed, optionally change the seed, correct rider-1 as a platform admin; the answer, the rider, its profile and
    the records."""
    out = {}

    async def check(db):
        await _support_seed(db)
        if prepare:
            await prepare(db)
        try:
            out["answer"] = await _call(db, PA, "rider-1", body)
        except Exception as error:   # noqa: BLE001  (the in-process client raises an app error in the test)
            out["answer"] = error
        out["rider"] = await db.riders.find_one({"id": "rider-1"}, {"_id": 0})
        out["profile"] = await db.student_profiles.find_one({"id": "stu-1"}, {"_id": 0})
        out["records"] = await db[records.COLLECTION].find({}, {"_id": 0}).to_list(None)
    run_db(check)
    return out


@pytest.mark.parametrize("switches", SWITCHES)
def test_supports_correction_writes_its_record_only_with_both_switches_on(switches, support_rows, monkeypatch):
    _switch(monkeypatch, switches)
    applied = _spy(monkeypatch, "apply_support")
    out = _support({"birthdate": _born(14), "reason": REASON})
    assert out["answer"].status_code == 200, out["answer"].text
    assert out["rider"]["birthdate"] == _born(14)
    intent, outcome = _support_phase(support_rows, "intent"), _support_phase(support_rows, "outcome")
    if not _both_on(switches):
        assert out["records"] == [] and applied == [{}]   # called as before, with no record keyword at all
        assert (intent["context"], outcome["context"], "entry_id" in intent) == (None, None, False)
        return
    (record,) = out["records"]
    action_id = intent["metadata"]["action_id"]
    assert record["audit_action_id"] == action_id == outcome["metadata"]["action_id"]
    assert intent["entry_id"] == f"{action_id}:intent"
    assert [call["record"]["id"] for call in applied] == [record["id"]]
    context = {"authority": {"kind": "platform_role", "ref": "platform_admin"},
               "after": {"resource_type": "correction_record", "id": record["id"],
                         "fields": ["birthdate", "account_user_id"]}}
    assert (intent["context"], outcome["context"]) == (context, context)
    assert audit.context_problem(intent["context"], PA) is None


def test_supports_record_names_the_rider_the_reason_and_the_platform_role(support_rows, monkeypatch):
    _switch(monkeypatch, ON)
    out = _support({"birthdate": _born(14), "reason": REASON})
    assert out["answer"].status_code == 200, out["answer"].text
    (record,) = out["records"]
    assert {key: record[key] for key in ("kind", "target", "fields", "before", "after", "reason", "operator",
                                         "authority", "retry_key")} == {
        "kind": "barn_age", "target": {"resource_type": "rider", "id": "rider-1", "barn_id": "barn-1"},
        "fields": ["birthdate", "account_user_id"], "before": None, "after": None, "reason": {"text": REASON},
        "operator": {"user_id": "pa-1", "role": "admin", "platform_role": "platform_admin"},
        "authority": {"kind": "platform_role", "ref": "platform_admin"}, "retry_key": None}
    content = repr({key: record[key] for key in ("fields", "before", "after", "reason", "operator", "authority")})
    assert _born(14) not in content and _born(15) not in content


def test_a_store_failure_in_supports_transaction_leaves_the_rider_its_profile_and_the_record_unwritten(support_rows,
                                                                                                       monkeypatch):
    _switch(monkeypatch, ON)
    seen = []
    monkeypatch.setattr(records, "write", _failing_write(OperationFailure("synthetic", code=2), seen))
    out = _support({"birthdate": _born(14), "reason": REASON})
    assert _support_answered(out) == (503, rider_ages.NOT_SAVED)
    assert [(s["in_transaction"], s["rider"]["birthdate"]) for s in seen] == [(True, _born(14))]
    assert (out["rider"]["birthdate"], out["rider"]["account_user_id"]) == (_born(15), "adult-1")
    assert out["profile"]["birthdate"] == _born(15)
    assert out["records"] == []
    outcome = _support_phase(support_rows, "outcome")
    assert (outcome["outcome"], outcome["metadata"]["external_started_at"]) == ("failed", None)


def test_a_lost_commit_on_supports_route_is_answered_and_audited_as_uncertain(support_rows, monkeypatch):
    _switch(monkeypatch, ON)
    _commit_answer_lost(monkeypatch)
    out = _support({"birthdate": _born(14), "reason": REASON})
    assert _support_answered(out) == (503, rider_ages.UNCONFIRMED)
    outcome = _support_phase(support_rows, "outcome")
    assert outcome["outcome"] == "uncertain" and outcome["metadata"]["external_started_at"]


@pytest.mark.parametrize("switches", SWITCHES[:3])
def test_with_a_switch_off_a_store_failure_on_supports_route_is_as_before(switches, support_rows, monkeypatch):
    _switch(monkeypatch, switches)
    from core import adulthood

    async def fails(*_args, **_kwargs):
        raise OperationFailure("synthetic", code=2)
    monkeypatch.setattr(adulthood, "case_after_correction", fails)
    out = _support({"birthdate": _born(14), "reason": REASON})
    # Raised through the route, as before: a server error, and an outcome the store may or may not have applied.
    assert _support_answered(out) == ("OperationFailure", None)
    assert out["rider"]["birthdate"] == _born(15) and out["records"] == []
    outcome = _support_phase(support_rows, "outcome")
    assert outcome["outcome"] == "uncertain" and outcome["metadata"]["external_started_at"]


def test_supports_first_recording_on_the_row_writes_its_record(support_rows, monkeypatch):
    """Support's route is a correction even for a row with no age of its own (its audit action says so): the record
    names the row's fields it sets."""
    _switch(monkeypatch, ON)

    async def no_age(db):
        await db.riders.update_one({"id": "rider-1"}, {"$unset": {"birthdate": "", "minor_status": ""}})
    out = _support({"birthdate": _born(14), "reason": REASON}, prepare=no_age)
    assert out["answer"].status_code == 200, out["answer"].text
    assert out["rider"]["birthdate"] == _born(14)
    assert [record["fields"] for record in out["records"]] == [["birthdate", "minor_status", "account_user_id"]]
    assert _support_phase(support_rows, "intent")["context"]["after"]["id"] == out["records"][0]["id"]


def test_a_support_correction_of_the_profile_alone_writes_no_record_and_names_who_acted(support_rows, monkeypatch):
    """The row already holds the date and no paying account; only its student profile's date changes. A barn_age
    record names a rider row, so none is written (a known limit); the rows name who acted."""
    _switch(monkeypatch, ON)

    async def row_holds_the_date(db):
        await db.riders.update_one({"id": "rider-1"}, {"$set": {"birthdate": _born(14)},
                                                       "$unset": {"account_user_id": ""}})
    out = _support({"birthdate": _born(14), "reason": REASON}, prepare=row_holds_the_date)
    assert out["answer"].status_code == 200, out["answer"].text
    assert out["profile"]["birthdate"] == _born(14)
    assert out["records"] == []
    for phase in ("intent", "outcome"):
        assert _support_phase(support_rows, phase)["context"] == {
            "authority": {"kind": "platform_role", "ref": "platform_admin"}}


def test_a_rider_changed_meanwhile_on_supports_route_is_refused_with_no_record(support_rows, monkeypatch):
    _switch(monkeypatch, ON)
    real = rider_ages.write_guard
    monkeypatch.setattr(rider_ages, "write_guard", lambda rider, scope: {**real(rider, scope), "changed": True})
    out = _support({"birthdate": _born(14), "reason": REASON})
    assert out["answer"].status_code == 409
    assert out["rider"]["birthdate"] == _born(15)
    assert out["records"] == []
    assert _support_phase(support_rows, "outcome")["outcome"] == "refused"


def test_a_barn_route_failure_is_still_logged_by_the_barn_age_module(client, isolated_app_database, monkeypatch,
                                                                     caplog):
    """The store-failure helpers moved to core/corrections.py (PR 3e); a barn age's lines keep their own logger."""
    db = isolated_app_database
    _world(db, client)
    _switch(monkeypatch, ON)
    monkeypatch.setattr(records, "write", _failing_write(OperationFailure("synthetic secret words", code=2), []))
    with caplog.at_level("ERROR"):
        _answered(lambda: _put(client, "rider-adult", age=41, reason=REASON))
    lines = [(r.name, r.getMessage()) for r in caplog.records if "correction not" in r.getMessage()]
    assert lines == [("core.barn_age_corrections", "rider age correction not saved (OperationFailure code=2)")]
