"""FF-43-R004 PR 3g: a retention run removes the correction records a lifted legal hold left behind (the lead, #1672
7899467897 c).

A purge removes a row's correction records with it (core.corrections.forget), but keeps those a current hold names
(PR 3a). Until now nothing came back for them once the hold lifted and the row was gone. Each run now ends with a step
(``correction_records_left_behind``) that removes the records of a removed type of row (``corrections.FOLLOWS``)
whose row is gone and that no current hold names. It is bounded per run and audited as ``retention.purged``.

The lead's pins: a record a current hold names stays; once that hold has lifted and its row is gone, the next run
removes it; a record whose row still exists is never touched.

Real MongoDB, on the test's own database."""
from __future__ import annotations

import pytest

from core import corrections, retention
from test_care_editor_recovery import run_db
from test_correction_record_retention import LONG_AGO, RECENT, SUPPORT, _quiet_audit, _record

PHASE = "correction_records_left_behind"


async def _ids(db):
    return sorted(r["id"] for r in await db[corrections.COLLECTION].find({}, {"id": 1}).to_list(None))


def _left_behind_audits(audited):
    return [a for a in audited if a.get("action") == "retention.purged"
            and a.get("resource_id") == corrections.COLLECTION]


def test_a_held_record_stays_and_goes_on_the_next_run_once_its_hold_lifts(monkeypatch):
    audited = _quiet_audit(monkeypatch)

    async def check(db):
        await db.expenses.insert_one({"id": "exp_old", "barn_id": "b1", "created_at": LONG_AGO})
        await db[corrections.COLLECTION].insert_many([_record("cr_held", "expense", "expense", "exp_old"),
                                                      _record("cr_free", "expense", "expense", "exp_old")])
        hold = await retention.place_legal_hold(
            db, reference="RH-9", reason="Synthetic hold",
            scope={"collection": corrections.COLLECTION, "record_id": "cr_held"}, placed_by=SUPPORT)
        first = await retention.run_retention_job(db, apply=True, trigger="admin", actor=SUPPORT)
        assert await db.expenses.find_one({"id": "exp_old"}) is None
        assert await _ids(db) == ["cr_held"]   # the hold keeps it as its row goes
        assert first["phases"][PHASE]["collections"]["expenses"] == {"candidates": 0, "held": 1, "purged": 0}
        again = await retention.run_retention_job(db, apply=True, trigger="admin", actor=SUPPORT)
        assert await _ids(db) == ["cr_held"]   # still held: still kept
        assert again["phases"][PHASE]["collections"]["expenses"]["held"] == 1
        assert _left_behind_audits(audited) == []
        await retention.lift_legal_hold(db, hold["id"], lifted_by=SUPPORT, note="Matter closed")
        after = await retention.run_retention_job(db, apply=True, trigger="admin", actor=SUPPORT)
        assert await _ids(db) == []
        assert after["phases"][PHASE]["collections"]["expenses"] == {"candidates": 1, "held": 0, "purged": 1}
        [purged] = _left_behind_audits(audited)
        assert purged["resource_type"] == "collection"
        assert {k: purged["metadata"][k] for k in ("run_id", "count", "correction_records", "rows_of", "phase")} == {
            "run_id": after["id"], "count": 1, "correction_records": 1, "rows_of": "expenses", "phase": PHASE}
    run_db(check)


def test_a_record_whose_row_still_exists_is_never_touched(monkeypatch):
    """Whatever its age, and whether its row is current, archived or not yet due: as long as the row is there, its
    records stay. Records of types no pass removes (``corrections.KEPT_WITH``) are never looked at."""
    _quiet_audit(monkeypatch)

    async def check(db):
        await db.expenses.insert_one({"id": "exp_live", "barn_id": "b1", "created_at": RECENT})
        await db.medication_administration_logs.insert_one({"id": "dose_archived", "barn_id": "b1",
                                                            "archived_at": RECENT, "corrections": [{"at": RECENT}]})
        await db.medication_logs.insert_one({"id": "log_live", "barn_id": "b1"})
        kept = [_record("cr_exp", "expense", "expense", "exp_live"),
                _record("cr_dose", "dose", "medication_administration_log", "dose_archived"),
                _record("cr_log", "dose", "medication_log", "log_live"),
                # No row for any of these, but no pass removes their types.
                _record("cr_msg", "message", "message", "msg_gone"),
                _record("cr_done", "care_task_outcome", "task_completion", "tc_gone"),
                _record("cr_user", "birthdate", "user", "user_gone"),
                _record("cr_rider", "barn_age", "rider", "rider_gone")]
        for record in kept:
            record["at"] = LONG_AGO
        await db[corrections.COLLECTION].insert_many(kept)
        run = await retention.run_retention_job(db, apply=True, trigger="admin", actor=SUPPORT)
        assert await _ids(db) == sorted(r["id"] for r in kept)
        assert sorted(run["phases"][PHASE]["collections"]) == sorted(corrections.FOLLOWS)
        for stats in run["phases"][PHASE]["collections"].values():
            assert stats == {"candidates": 0, "held": 0, "purged": 0}
    run_db(check)


def test_each_type_of_record_is_looked_for_in_its_own_collection(monkeypatch):
    """A row of the same id in another collection is another record: it keeps nothing."""
    _quiet_audit(monkeypatch)

    async def check(db):
        await db.medication_administration_logs.insert_one({"id": "shared_1", "barn_id": "b1"})
        await db.medication_logs.insert_one({"id": "shared_2", "barn_id": "b1"})
        await db[corrections.COLLECTION].insert_many([
            _record("cr_dose_here", "dose", "medication_administration_log", "shared_1"),
            _record("cr_log_elsewhere", "dose", "medication_log", "shared_1"),
            _record("cr_exp_elsewhere", "expense", "expense", "shared_2")])
        run = await retention.run_retention_job(db, apply=True, trigger="admin", actor=SUPPORT)
        assert await _ids(db) == ["cr_dose_here"]
        # Each type's search finds its own records only: one expense, no Health Care Logs record, one medication log.
        assert {name: stats["candidates"] for name, stats in run["phases"][PHASE]["collections"].items()} == {
            "expenses": 1, "medication_administration_logs": 0, "medication_logs": 1}
    run_db(check)


def test_a_dry_run_counts_the_records_left_behind_and_removes_none(monkeypatch):
    audited = _quiet_audit(monkeypatch)

    async def check(db):
        await db[corrections.COLLECTION].insert_many([_record("cr_1", "expense", "expense", "exp_gone"),
                                                      _record("cr_2", "dose", "medication_log", "log_gone")])
        dry = await retention.run_retention_job(db, apply=False, trigger="admin", actor=SUPPORT)
        assert await _ids(db) == ["cr_1", "cr_2"]
        stats = dry["phases"][PHASE]["collections"]
        assert stats["expenses"] == {"candidates": 1, "held": 0, "purged": 1}   # what an apply run would do
        assert stats["medication_logs"] == {"candidates": 1, "held": 0, "purged": 1}
        assert _left_behind_audits(audited) == []
    run_db(check)


def test_the_step_is_bounded_per_run(monkeypatch):
    _quiet_audit(monkeypatch)

    async def check(db):
        # Stored last-first, so the first by id are not the first stored.
        await db[corrections.COLLECTION].insert_many(
            [_record(f"cr_{n}", "expense", "expense", f"exp_gone_{n}") for n in (2, 1, 0)])
        first = await retention.run_retention_job(db, apply=True, trigger="admin", actor=SUPPORT, limit=2)
        assert first["phases"][PHASE]["collections"]["expenses"]["purged"] == 2
        assert await _ids(db) == ["cr_2"]   # the first two by id went
        second = await retention.run_retention_job(db, apply=True, trigger="admin", actor=SUPPORT, limit=2)
        assert second["phases"][PHASE]["collections"]["expenses"]["purged"] == 1
        assert await _ids(db) == []
    run_db(check)


@pytest.mark.parametrize("scope", [
    pytest.param({"collection": corrections.COLLECTION, "user_id": "op_held"}, id="its operator"),
    pytest.param({"user_id": "op_held"}, id="its operator, in every collection"),
    pytest.param({"collection": corrections.COLLECTION, "barn_id": "b_records"}, id="its barn"),
])
def test_a_hold_on_the_records_operator_or_barn_keeps_a_record_left_behind(monkeypatch, scope):
    _quiet_audit(monkeypatch)

    async def check(db):
        held = _record("cr_held", "expense", "expense", "exp_gone")
        held["operator"]["user_id"] = "op_held"
        held["target"]["barn_id"] = "b_records"
        await db[corrections.COLLECTION].insert_many([held, _record("cr_free", "expense", "expense", "exp_gone_2")])
        await retention.place_legal_hold(db, reference="RH-10", reason="Synthetic hold", scope=scope,
                                         placed_by=SUPPORT)
        run = await retention.run_retention_job(db, apply=True, trigger="admin", actor=SUPPORT)
        assert await _ids(db) == ["cr_held"]
        assert run["phases"][PHASE]["collections"]["expenses"] == {"candidates": 1, "held": 1, "purged": 1}
    run_db(check)


def test_a_hold_scoped_to_another_collection_keeps_no_record_left_behind(monkeypatch):
    _quiet_audit(monkeypatch)

    async def check(db):
        record = _record("cr_1", "expense", "expense", "exp_gone")
        record["operator"]["user_id"] = "op_held"
        await db[corrections.COLLECTION].insert_one(record)
        await retention.place_legal_hold(db, reference="RH-11", reason="Synthetic hold",
                                         scope={"collection": "invoices", "user_id": "op_held"}, placed_by=SUPPORT)
        await retention.run_retention_job(db, apply=True, trigger="admin", actor=SUPPORT)
        assert await _ids(db) == []
    run_db(check)


def test_a_record_that_names_no_row_is_never_touched(monkeypatch):
    """A record whose target id isn't text can't be matched to a row, so it isn't taken for one left behind."""
    _quiet_audit(monkeypatch)

    async def check(db):
        no_id = _record("cr_no_id", "expense", "expense", "x")
        del no_id["target"]["id"]
        odd = _record("cr_number", "expense", "expense", 7)
        await db[corrections.COLLECTION].insert_many([no_id, odd])
        run = await retention.run_retention_job(db, apply=True, trigger="admin", actor=SUPPORT)
        assert await _ids(db) == ["cr_no_id", "cr_number"]
        assert run["phases"][PHASE]["collections"]["expenses"]["candidates"] == 0
    run_db(check)


def test_the_step_adds_nothing_to_the_runs_totals(monkeypatch):
    """The totals count the app's own rows, as before; a row's records were never in them either."""
    _quiet_audit(monkeypatch)

    async def check(db):
        await db[corrections.COLLECTION].insert_one(_record("cr_1", "expense", "expense", "exp_gone"))
        run = await retention.run_retention_job(db, apply=True, trigger="admin", actor=SUPPORT)
        assert run["phases"][PHASE]["collections"]["expenses"]["purged"] == 1
        assert run["totals"] == {"candidates": 0, "held": 0, "purged": 0, "objects_deleted": 0, "object_failures": 0}
    run_db(check)


def test_forget_left_behind_removes_only_unheld_records_of_its_own_type():
    """Whatever ids it is given: a record a hold names, or one of another type, stays."""
    async def check(db):
        await db[corrections.COLLECTION].insert_many([
            _record("cr_free", "expense", "expense", "exp_gone"), _record("cr_held", "expense", "expense", "exp_gone"),
            _record("cr_log", "dose", "medication_log", "log_gone")])
        removed = await corrections.forget_left_behind(db, "expenses", ["cr_free", "cr_held", "cr_log"],
                                                       keep=[{"id": "cr_held"}])
        assert removed == 1 and await _ids(db) == ["cr_held", "cr_log"]
        assert await corrections.forget_left_behind(db, "messages", ["cr_held"]) == 0   # no pass removes messages
        assert await _ids(db) == ["cr_held", "cr_log"]
    run_db(check)
