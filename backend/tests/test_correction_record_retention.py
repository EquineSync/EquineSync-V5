"""FF-43-R004 PR 3a: what the correction record needs before PR 3 moves a kind onto it (the owner's answers, 20 Dec,
#1672 7880560922). Each kind has its own switch and writes only with ``audit_context`` on too; a caller can build a
record first, name it in its audit row, then write it; each kind corrects only its own types of record; and each
record goes when the record it corrects goes. A purge of expenses or of archived dose records (core/retention.py),
and the deletion of a moved horse's medication logs (core/horse_moves.delete_retained, tested in
test_horse_moves_fd49.py), remove the records of what they remove. Every other type of record a kind corrects is
never removed, so its records are kept.
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone

import pytest

from core import audit, corrections, horse_moves, retention
from test_care_editor_recovery import run_db
from test_correction_records import ALL_ON, TARGETS, _parts, _Untouched

KINDS = sorted(corrections.KINDS)


def _features(monkeypatch, value):
    monkeypatch.setenv("IDENTITY_FEATURES", value)


# ---------------------------------------------------------------------------
# A switch per kind
# ---------------------------------------------------------------------------

def test_each_kind_has_its_own_switch():
    assert corrections.KIND_SWITCHES == {kind: f"correction_record_{kind}" for kind in corrections.KINDS}


@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize("store_on,kind_on", [(False, False), (True, False), (False, True), (True, True)])
def test_a_kind_writes_only_with_its_switch_and_audit_context_both_on(monkeypatch, kind, store_on, kind_on):
    """The lead's point 5: the four combinations, for each kind. With either off, nothing is read, checked or
    written, whatever the record holds."""
    tokens = ",".join(t for t, on in (("audit_context", store_on), (f"correction_record_{kind}", kind_on)) if on)
    _features(monkeypatch, tokens)
    assert corrections.kind_enabled(kind) is (store_on and kind_on)
    if not (store_on and kind_on):
        assert asyncio.run(corrections.record(_Untouched(), **_parts(kind, authority=None))) is None
        assert asyncio.run(corrections.write(_Untouched(), {"kind": kind})) is None
        return

    async def check(db):
        row = await corrections.record(db, **_parts(kind))
        assert await db[corrections.COLLECTION].find_one({"id": row["id"]}, {"_id": 0}) == row
    run_db(check)


def test_one_kinds_switch_turns_on_no_other(monkeypatch):
    _features(monkeypatch, "audit_context,correction_record_dose")
    assert [kind for kind in KINDS if corrections.kind_enabled(kind)] == ["dose"]
    for kind in KINDS:
        if kind != "dose":
            assert asyncio.run(corrections.record(_Untouched(), **_parts(kind))) is None, kind


def test_the_switches_read_like_every_other_feature_token():
    env = {"IDENTITY_FEATURES": " Audit_Context , CORRECTION_RECORD_MESSAGE ,guardian_terms"}
    assert corrections.kind_enabled("message", env) is True
    assert corrections.kind_enabled("dose", env) is False
    for odd in (None, "", ["message"], "horse", 3):
        assert corrections.kind_enabled(odd, {"IDENTITY_FEATURES": ALL_ON}) is False, odd
    assert corrections.kind_enabled("message", {}) is False


# ---------------------------------------------------------------------------
# Build first, name it in the audit row, then write it
# ---------------------------------------------------------------------------

def test_a_record_built_first_is_written_as_built_and_its_audit_row_can_name_it(monkeypatch):
    """The owner's answers, point 3 of the proposal: the caller builds the record, puts its reference in the audit
    context's ``after``, then writes it, inside the kind's transaction where there is one."""
    _features(monkeypatch, ALL_ON)

    async def check(db):
        await corrections.ensure_indexes(db)
        row = corrections.build(**_parts("message", audit_action_id="act_1"))
        context = {"authority": row["authority"], "after": corrections.audit_reference(row)}
        assert audit.context_problem(context, {"id": row["operator"]["user_id"]}) is None
        written = await corrections.write(db, row)
        assert written == row
        assert await db[corrections.COLLECTION].find_one({"id": row["id"]}, {"_id": 0}) == row
        # A retry builds a new row with the same key: the first row comes back, and nothing else is written.
        again = await corrections.write(db, corrections.build(**_parts("message", retry_key="m_1")))
        assert await corrections.write(db, corrections.build(**_parts("message", retry_key="m_1"))) == again
        assert await db[corrections.COLLECTION].count_documents({}) == 2
    run_db(check)


@pytest.mark.parametrize("change", [
    pytest.param(lambda row: {**row, "extra": 1}, id="an extra key"),
    pytest.param(lambda row: {k: v for k, v in row.items() if k != "at"}, id="no time"),
    pytest.param(lambda row: {**row, "id": ""}, id="no id"),
    pytest.param(lambda row: {**row, "at": 5}, id="a time that isn't text"),
    pytest.param(lambda row: {**row, "correlation_id": 5}, id="a correlation id that isn't text"),
    pytest.param(lambda row: {**row, "operator": {**row["operator"], "email": "a@example.test"}},
                 id="an operator's email"),
    pytest.param(lambda row: {**row, "operator": {**row["operator"], "user_id": ""}}, id="no operator"),
    pytest.param(lambda row: {**row, "operator": "mgr_1"}, id="an operator that isn't a record"),
    pytest.param(lambda row: {**row, "operator": {k: v for k, v in row["operator"].items() if k != "platform_role"}},
                 id="an operator missing a part"),
    pytest.param(lambda row: {**row, "operator": {**row["operator"], "on_behalf_of": None}},
                 id="an operator acting for no one"),
    pytest.param(lambda row: {**row, "target": {k: v for k, v in row["target"].items() if k != "barn_id"}},
                 id="a target without its barn"),
    pytest.param(lambda row: {**row, "reason": None}, id="no reason for a dose"),
    pytest.param(lambda row: {**row, "target": {**row["target"], "resource_type": "expense"}},
                 id="another kind's record"),
    pytest.param(lambda row: "not a row", id="not a row"),
])
def test_a_row_build_would_not_make_is_refused_before_the_store_is_touched(monkeypatch, change):
    _features(monkeypatch, ALL_ON)
    row = change(corrections.build(**_parts("dose")))
    if not isinstance(row, dict):
        assert asyncio.run(corrections.write(_Untouched(), row)) is None   # no kind, so no switch is on
        return
    with pytest.raises(corrections.CorrectionRecordInvalid):
        asyncio.run(corrections.write(_Untouched(), row))


def test_a_row_naming_the_person_acted_for_keeps_it(monkeypatch):
    _features(monkeypatch, ALL_ON)
    row = corrections.build(**_parts("dose", on_behalf_of={"kind": "user", "id": "owner_9"}))

    async def check(db):
        assert await corrections.write(db, row) == row
    run_db(check)
    tampered = {**row, "operator": {**row["operator"], "on_behalf_of": {"kind": "user"}}}
    with pytest.raises(corrections.CorrectionRecordInvalid):
        asyncio.run(corrections.write(_Untouched(), tampered))


# ---------------------------------------------------------------------------
# Each kind corrects its own types of record
# ---------------------------------------------------------------------------

def test_each_kind_corrects_only_its_own_types_of_record():
    assert corrections.KIND_TARGETS == {
        "dose": {"medication_administration_log", "medication_log", "task_completion"},
        "expense": {"expense"}, "message": {"message"}, "care_task_outcome": {"task_completion"},
        "birthdate": {"user"}, "barn_age": {"rider"}}
    for kind in KINDS:
        for resource_type in sorted(set().union(*corrections.KIND_TARGETS.values())):
            target = {**TARGETS[kind][0], "resource_type": resource_type}
            why = corrections.problem(**_parts(kind, target=target))
            if resource_type in corrections.KIND_TARGETS[kind]:
                assert why is None, (kind, resource_type)
            else:
                assert why == "target: not a type of record this kind corrects", (kind, resource_type)


def test_every_type_a_kind_corrects_is_either_removed_with_its_records_or_never_removed():
    """The owner's rule (20 Dec): a record goes when the record it corrects goes. Where a pass removes rows of a type,
    it removes their records (``FOLLOWS``); every other type is in no removing pass, so its records are kept."""
    assert corrections.FOLLOWS == {"expenses": "expense",
                                   "medication_administration_logs": "medication_administration_log",
                                   "medication_logs": "medication_log"}
    assert corrections.KEPT_WITH == {"messages": "message", "task_completions": "task_completion", "users": "user",
                                     "riders": "rider"}
    types = set().union(*corrections.KIND_TARGETS.values())
    assert set(corrections.FOLLOWS.values()) | set(corrections.KEPT_WITH.values()) == types
    removing = (set(retention.SOFT_DELETE_COLLECTIONS) | set(retention.LEGAL_RECORD_COLLECTIONS)
                | set(retention.CLINICAL_RECORD_COLLECTIONS) | set(retention.DELETED_ACCOUNT_COLLECTIONS)
                | set(retention.RIDER_HEALTH_PERSON_COLLECTIONS) | set(retention.ABANDONED_UPLOAD_COLLECTIONS)
                | set(horse_moves.RETAINED_COLLECTIONS) | {"medication_logs"})
    assert set(corrections.FOLLOWS) <= removing
    assert not set(corrections.KEPT_WITH) & removing


# ---------------------------------------------------------------------------
# A purge takes the records of what it removes
# ---------------------------------------------------------------------------

LONG_AGO = (datetime.now(timezone.utc) - timedelta(days=8 * 365)).isoformat()
RECENT = (datetime.now(timezone.utc) - timedelta(days=30)).isoformat()
SUPPORT = {"id": "support-1", "role": "super_admin", "full_name": "Support"}


def _record(row_id, kind, resource_type, target_id):
    """A stored record as build() makes it, for the purge tests."""
    return {"id": row_id, "kind": kind, "target": {"resource_type": resource_type, "id": target_id, "barn_id": "b1"},
            "fields": ["amount"], "before": {"amount": 1}, "after": {"amount": 2}, "reason": {"text": "Typo"},
            "operator": {"user_id": "mgr_1", "role": "barn_manager", "platform_role": None},
            "authority": {"kind": "barn_role", "ref": "barn_manager"}, "at": RECENT, "correlation_id": None,
            "retry_key": None, "audit_action_id": None}


def _quiet_audit(monkeypatch):
    rows = []

    async def record(**kwargs):
        rows.append(kwargs)
    monkeypatch.setattr("core.audit.record", record)
    return rows


def test_a_purged_expense_takes_its_correction_records_and_nothing_else(monkeypatch):
    audited = _quiet_audit(monkeypatch)

    async def check(db):
        await db.expenses.insert_many([{"id": "exp_old", "barn_id": "b1", "created_at": LONG_AGO},
                                       {"id": "exp_new", "barn_id": "b1", "created_at": RECENT}])
        # A legal record no kind corrects: its purge's audit row is as before.
        await db.billing_actions.insert_one({"id": "ba_old", "barn_id": "b1", "created_at": LONG_AGO})
        await db[corrections.COLLECTION].insert_many([
            _record("cr_1", "expense", "expense", "exp_old"), _record("cr_2", "expense", "expense", "exp_old"),
            _record("cr_3", "expense", "expense", "exp_new"),
            # The same id on a record another kind corrects is another record.
            _record("cr_4", "message", "message", "exp_old")])
        await retention.run_retention_job(db, apply=True, trigger="admin", actor=SUPPORT)
        assert await db.expenses.find_one({"id": "exp_old"}) is None
        left = sorted(r["id"] for r in await db[corrections.COLLECTION].find({}, {"id": 1}).to_list(None))
        assert left == ["cr_3", "cr_4"]
        [purged] = [a for a in audited if a.get("action") == "retention.purged" and a.get("resource_id") == "expenses"]
        assert purged["metadata"]["correction_records"] == 2
        [other] = [a for a in audited if a.get("action") == "retention.purged"
                   and a.get("resource_id") == "billing_actions"]
        assert "correction_records" not in other["metadata"]
    run_db(check)


def test_an_archived_dose_record_on_its_clinical_schedule_takes_its_correction_records(monkeypatch):
    _quiet_audit(monkeypatch)

    async def check(db):
        await db.medication_administration_logs.insert_many([
            {"id": "dose_old", "barn_id": "b1", "archived_at": LONG_AGO, "corrections": [{"at": LONG_AGO}]},
            {"id": "dose_live", "barn_id": "b1", "corrections": [{"at": RECENT}]}])
        await db[corrections.COLLECTION].insert_many([
            _record("cr_old", "dose", "medication_administration_log", "dose_old"),
            _record("cr_live", "dose", "medication_administration_log", "dose_live"),
            # A medication log of the same id is another record: only a horse move removes those.
            _record("cr_log", "dose", "medication_log", "dose_old")])
        await retention.run_retention_job(db, apply=True, trigger="admin", actor=SUPPORT)
        assert await db.medication_administration_logs.find_one({"id": "dose_old"}) is None
        left = sorted(r["id"] for r in await db[corrections.COLLECTION].find({}, {"id": 1}).to_list(None))
        assert left == ["cr_live", "cr_log"]
    run_db(check)


def test_a_held_row_keeps_its_records_and_a_dry_run_removes_none(monkeypatch):
    audited = _quiet_audit(monkeypatch)

    async def check(db):
        await db.expenses.insert_many([{"id": "exp_held", "barn_id": "b_held", "created_at": LONG_AGO},
                                       {"id": "exp_old", "barn_id": "b1", "created_at": LONG_AGO}])
        await db[corrections.COLLECTION].insert_many([_record("cr_held", "expense", "expense", "exp_held"),
                                                      _record("cr_old", "expense", "expense", "exp_old")])
        await retention.place_legal_hold(db, reference="RH-1", reason="Synthetic hold", scope={"barn_id": "b_held"},
                                         placed_by=SUPPORT)
        await retention.run_retention_job(db, apply=False, trigger="admin", actor=SUPPORT)
        assert await db[corrections.COLLECTION].count_documents({}) == 2
        assert not [a for a in audited if a.get("action") == "retention.purged"]
        await retention.run_retention_job(db, apply=True, trigger="admin", actor=SUPPORT)
        left = [r["id"] for r in await db[corrections.COLLECTION].find({}, {"id": 1}).to_list(None)]
        assert left == ["cr_held"]
        assert await db.expenses.find_one({"id": "exp_held"}) is not None
    run_db(check)


def test_the_records_go_first_so_a_failed_removal_is_tried_again_with_the_row(monkeypatch):
    """The records go before their row: if removing them fails, the row stays a candidate, and the next run removes
    both. No record ever outlives the row it copies."""
    _quiet_audit(monkeypatch)
    real = corrections.forget
    calls = []

    async def failing(db, collection, ids):
        calls.append(list(ids))
        raise RuntimeError("synthetic store failure")

    async def check(db):
        await db.expenses.insert_one({"id": "exp_old", "barn_id": "b1", "created_at": LONG_AGO})
        await db[corrections.COLLECTION].insert_one(_record("cr_1", "expense", "expense", "exp_old"))
        monkeypatch.setattr(corrections, "forget", failing)
        with pytest.raises(RuntimeError):
            await retention.run_retention_job(db, apply=True, trigger="admin", actor=SUPPORT)
        assert calls == [["exp_old"]]
        assert await db.expenses.find_one({"id": "exp_old"}) is not None   # the row waits for its records
        monkeypatch.setattr(corrections, "forget", real)
        await retention.run_retention_job(db, apply=True, trigger="admin", actor=SUPPORT)
        assert await db.expenses.find_one({"id": "exp_old"}) is None
        assert await db[corrections.COLLECTION].count_documents({}) == 0
    run_db(check)


def test_forget_removes_only_records_of_the_rows_named(monkeypatch):
    async def check(db):
        await db[corrections.COLLECTION].insert_many([
            _record("cr_1", "expense", "expense", "e1"), _record("cr_2", "expense", "expense", "e2"),
            _record("cr_3", "dose", "medication_log", "e1")])
        assert await corrections.forget(db, "expenses", ["e1"]) == 1
        assert await corrections.forget(db, "expenses", []) == 0
        # A collection whose rows no pass removes has no records to forget.
        assert await corrections.forget(db, "messages", ["e2"]) == 0
        left = sorted(r["id"] for r in await db[corrections.COLLECTION].find({}, {"id": 1}).to_list(None))
        assert left == ["cr_2", "cr_3"]
    run_db(check)
