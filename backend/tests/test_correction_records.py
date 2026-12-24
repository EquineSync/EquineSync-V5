"""FF-43-R004 PR 2: the common correction record (core/corrections.py), behind IDENTITY_FEATURES=audit_context, with no
caller yet (the lead's answers on #1672). One append-only row per correction in ``correction_records``: the kind, the
record corrected, the fields, before and after where the kind already keeps values, the reason, the signed-in operator
and the authority. A record that doesn't validate is refused before anything is written; with the switch off nothing is
read, checked or written. Pure checks first, then the store on a real MongoDB (own databases, so each test makes the
indexes itself: these tests don't run start-up), then start-up and what deletion and the clean-ups do with the rows.
"""
from __future__ import annotations

import ast
import asyncio
import inspect
import math
import os
import re
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import bson
import pytest
from pymongo.errors import DocumentTooLarge, DuplicateKeyError, PyMongoError

from core import account_lifecycle, audit, corrections, retention
from core.logging_config import audit_correlation_var
from test_care_editor_recovery import run_db

MANAGER = {"id": "mgr_1", "role": "barn_manager", "platform_role": None, "email": "manager@example.test",
           "full_name": "Synthetic Manager"}
AS_MANAGER = {"kind": "barn_role", "ref": "barn_manager"}
REASON = {"text": "Entered against the wrong horse"}
TARGETS = {
    "dose": ({"resource_type": "medication_administration_log", "id": "dose_1", "barn_id": "barn_1"}, ["dose_amount"],
             {"dose_amount": "5 ml"}, {"dose_amount": "2.5 ml"}),
    "expense": ({"resource_type": "expense", "id": "exp_1", "barn_id": "barn_1"}, ["amount", "vendor"],
                {"amount": 40, "vendor": "Feed Co"}, {"amount": 45.5, "vendor": "Feed Co."}),
    "care_task_outcome": ({"resource_type": "task_completion", "id": "comp_1", "barn_id": "barn_1"},
                          ["outcome", "progress"], {"outcome": "done", "progress": False},
                          {"outcome": "partial", "progress": True}),
    "message": ({"resource_type": "message", "id": "msg_1", "barn_id": "barn_1"}, ["body"], {"version": 1},
                {"version": 2}),
    "birthdate": ({"resource_type": "user", "id": "user_1", "barn_id": None}, ["birthdate", "minor_status"], None,
                  None),
    "barn_age": ({"resource_type": "rider", "id": "rider_1", "barn_id": "barn_1"}, ["birthdate"], None, None),
}


def _parts(shape="dose", **over):
    """A valid correction of the ``shape`` kind; ``over`` replaces any part, the kind included."""
    target, fields, before, after = TARGETS[shape]
    return {"kind": shape, "target": dict(target), "fields": list(fields),
            "before": dict(before) if before is not None else None,
            "after": dict(after) if after is not None else None,
            "reason": dict(REASON), "user": dict(MANAGER), "authority": dict(AS_MANAGER), **over}


# The store's switch and every kind's own (FF-43-R004 PR 3a): a kind writes only with both on.
ALL_ON = ("audit_context,correction_record_dose,correction_record_expense,correction_record_message,"
          "correction_record_care_task_outcome,correction_record_birthdate,correction_record_barn_age")


def _on(monkeypatch):
    monkeypatch.setenv("IDENTITY_FEATURES", ALL_ON)


class _Untouched:
    """A store that fails the test if anything reads or writes it."""

    def __getitem__(self, name):
        raise AssertionError(f"the store was touched: {name}")

    def __getattr__(self, name):
        raise AssertionError(f"the store was touched: {name}")


# ---------------------------------------------------------------------------
# What a record holds
# ---------------------------------------------------------------------------

def test_the_kinds_are_a_closed_list_and_each_keeps_values_versions_or_names_only():
    assert corrections.KINDS == {"dose", "expense", "message", "care_task_outcome", "birthdate", "barn_age"}
    # Values only where the kind already keeps them in its own history (the lead, point 2).
    assert corrections.VALUE_KINDS == {"dose", "expense", "care_task_outcome"}
    assert corrections.VERSION_KINDS == {"message"}
    assert corrections.NAME_ONLY_KINDS == {"birthdate", "barn_age"}
    assert len(corrections.VALUE_KINDS) + len(corrections.VERSION_KINDS) + len(corrections.NAME_ONLY_KINDS) == 6
    assert corrections.VALUE_KINDS | corrections.VERSION_KINDS | corrections.NAME_ONLY_KINDS == corrections.KINDS
    for unknown in ("horse", "Dose", None, ["dose"]):
        assert corrections.problem(**_parts(kind=unknown)) == "kind: unknown"


@pytest.mark.parametrize("kind", sorted(TARGETS))
def test_each_kind_makes_a_record(kind):
    assert corrections.problem(**_parts(kind)) is None
    row = corrections.build(**_parts(kind))
    assert (row["kind"], row["fields"], row["before"], row["after"]) == (kind, *TARGETS[kind][1:])


def test_only_a_message_may_leave_the_reason_out():
    """The lead, point 4: today's behaviour. A message's author may leave the reason out; every other kind needs one."""
    assert corrections.REASON_OPTIONAL_KINDS == frozenset({"message"})
    for kind in sorted(corrections.KINDS):
        expected = None if kind == "message" else "reason: missing"
        assert corrections.problem(**_parts(kind, reason=None)) == expected, kind
    assert corrections.build(**_parts("message", reason=None))["reason"] is None


def test_a_reason_is_exactly_text_within_the_longest_limit_any_kind_accepts():
    for bad in ({"text": " "}, {"text": ""}, {"text": "x", "code": "typo"}, "typo", {"text": 3}, {}):
        assert corrections.problem(**_parts(reason=bad)) == "reason: needs exactly text, as text", bad
        assert corrections.problem(**_parts("message", reason=bad)) == "reason: needs exactly text, as text", bad
    longest = corrections.MAX_REASON
    assert corrections.problem(**_parts(reason={"text": "x" * longest})) is None
    assert corrections.problem(**_parts(reason={"text": "x" * (longest + 1)})) == \
        f"reason: at most {longest} characters"


def test_the_reason_limit_is_the_longest_any_kind_accepts_today():
    """No kind can be refused for a reason it accepts itself: the care-task outcome's 1000 characters is the longest."""
    from core import (barn_age_corrections, birthdate_corrections, care_task_outcomes, dose_corrections,
                      expense_corrections, message_corrections)

    def care_accepts(length):
        try:
            care_task_outcomes.CorrectionIn(client_correction_id="cc_123456", completion_id="c1", outcome="done",
                                            reason="x" * length)
            return True
        except ValueError:
            return False
    assert care_accepts(1000) and not care_accepts(1001)
    assert corrections.MAX_REASON == max(dose_corrections.REASON_LIMIT, expense_corrections.MAX_REASON,
                                         message_corrections.MAX_REASON, birthdate_corrections.MAX_TEXT,
                                         barn_age_corrections.MAX_TEXT, 1000) == 1000


@pytest.mark.parametrize("kind", sorted(corrections.VALUE_KINDS))
def test_a_value_kind_keeps_a_value_before_and_after_for_exactly_its_fields(kind):
    parts = _parts(kind)
    field = parts["fields"][0]
    for side in ("before", "after"):
        why = f"{side}: needs a value for exactly each field"
        assert corrections.problem(**{**parts, side: None}) == why
        assert corrections.problem(**{**parts, side: [parts[side][field]]}) == why
        assert corrections.problem(**{**parts, side: {k: v for k, v in parts[side].items() if k != field}}) == why
        assert corrections.problem(**{**parts, side: {**parts[side], "other": 1}}) == why
    # A field that held nothing before keeps its null.
    assert corrections.problem(**{**parts, "before": dict.fromkeys(parts["fields"])}) is None


def test_a_value_is_anything_the_store_can_hold():
    """``before`` is copied from the kind's own stored record, so whatever that store holds must be accepted, or the
    correction that would repair an odd value is the one refused (the review): NaN, a date, bytes."""
    for kept in ({"a": [1, 2.5, None, True, "x", {"b": []}], "c": -(2 ** 63)}, math.nan, math.inf, b"5 ml",
                 datetime(2026, 12, 19, tzinfo=timezone.utc), [1, 2]):
        assert corrections.problem(**_parts(before={"dose_amount": kept})) is None, kept
        assert corrections.problem(**_parts(after={"dose_amount": kept})) is None, kept
    # What the store can't hold is refused before anything is written, never raised by the store as it encodes.
    for bad in ({1, 2}, object(), 2 ** 63, {"a\x00b": 1}, "\ud800", {3: "x"}):
        assert corrections.problem(**_parts(after={"dose_amount": bad})) == "after: a value can't be stored", bad
        assert corrections.problem(**_parts(before={"dose_amount": bad})) == "before: a value can't be stored", bad


def test_text_the_store_cant_hold_is_refused_wherever_it_is():
    lone = "\ud800"
    for part, value, why in (
            ("reason", {"text": "why " + lone}, "reason: a value can't be stored"),
            ("target", {"resource_type": "medication_administration_log", "id": "dose_" + lone},
             "target: a value can't be stored"),
            ("fields", ["birthdate" + lone], "fields: a value can't be stored"),
            ("authority", {"kind": "barn_role", "ref": "barn_manager" + lone}, "authority: a value can't be stored"),
            ("on_behalf_of", {"kind": "user", "id": "owner" + lone}, "on_behalf_of: a value can't be stored"),
            ("retry_key", "k" + lone, "retry_key: a value can't be stored"),
            ("audit_action_id", "act" + lone, "audit_action_id: a value can't be stored"),
            ("user", {**MANAGER, "role": "barn_manager" + lone}, "operator: a value can't be stored")):
        kind = "barn_age" if part == "fields" else "dose"
        assert corrections.problem(**_parts(kind, **{part: value})) == why, part
        with pytest.raises(corrections.CorrectionRecordInvalid):
            corrections.build(**_parts(kind, **{part: value}))


def test_a_record_too_large_to_store_is_refused():
    huge = "x" * corrections.MAX_RECORD_BYTES
    assert corrections.problem(**_parts(after={"dose_amount": huge})) == "the record is too large to store"
    assert corrections.problem(**_parts(after={"dose_amount": "x" * (corrections.MAX_RECORD_BYTES // 2 - 4096)},
                                        before={"dose_amount": "y" * (corrections.MAX_RECORD_BYTES // 2 - 4096)})) \
        is None
    assert corrections.MAX_RECORD_BYTES == 16 * 1024 * 1024


def test_the_size_check_counts_the_id_the_store_adds(monkeypatch):
    """The store adds an ``_id`` (17 bytes) as it inserts, so a record is refused when the stored document would pass
    MongoDB's limit, and kept when it fits exactly."""
    monkeypatch.setattr(corrections, "_now", lambda: datetime(2026, 12, 19, 12, 0, 0, 123456, tzinfo=timezone.utc))

    def stored_size(length):
        row = corrections.build(**_parts(after={"dose_amount": "x" * length}))
        return len(bson.encode({"_id": bson.ObjectId(), **row}))
    fits = corrections.MAX_RECORD_BYTES - stored_size(0)
    assert stored_size(fits) == corrections.MAX_RECORD_BYTES
    assert corrections.problem(**_parts(after={"dose_amount": "x" * fits})) is None
    assert corrections.problem(**_parts(after={"dose_amount": "x" * (fits + 1)})) == \
        "the record is too large to store"


def test_a_message_records_version_numbers_not_the_body():
    """The lead, point 2: a reference into the message's own versions, so its text is kept once."""
    assert corrections.problem(**_parts("message", before={"version": 7}, after={"version": 8})) is None
    for bad in ({"version": 0}, {"version": -1}, {"version": True}, {"version": "1"}, {"version": 1.0},
                {"version": 1, "body": "Hello"}, {"body": "Hello"}, None, {}):
        assert corrections.problem(**_parts("message", before=bad)) == \
            "before: needs exactly version, a whole number from 1", bad
    for bad in ({"version": 3}, {"version": 1}, {"version": 2, "body": "Hello"}, {"version": True}, None):
        assert corrections.problem(**_parts("message", after=bad)) == "after: needs exactly the next version", bad
    # The next version must still fit in 64 bits.
    last = 2 ** 63 - 1
    assert corrections.problem(**_parts("message", before={"version": last}, after={"version": last + 1})) == \
        "after: needs exactly the next version"


@pytest.mark.parametrize("kind", sorted(corrections.NAME_ONLY_KINDS))
def test_a_date_of_birth_or_a_barn_age_keeps_field_names_and_no_values(kind):
    """The lead, point 2: a minor's date of birth is stored once; its values stay in the audit rows' metadata."""
    parts = _parts(kind)
    for side in ("before", "after"):
        for bad in ({"birthdate": "2010-04-01"}, {}, {"birthdate": None}):
            assert corrections.problem(**{**parts, side: bad}) == f"{side}: must be null for this kind", bad
    assert corrections.problem(**{**parts, "fields": []}) == "fields: needs a list of distinct names, from 1 to 50"


def test_the_target_names_one_record():
    why = "target: needs resource_type and id as text, and barn_id as text or null"
    for bad in (None, "dose_1", {"resource_type": "expense"}, {"id": "exp_1"}, {"resource_type": "", "id": "exp_1"},
                {"resource_type": "expense", "id": " "}, {"resource_type": 1, "id": "exp_1"},
                {"resource_type": "expense", "id": "exp_1", "horse_id": "h1"},
                {"resource_type": "expense", "id": "exp_1", "barn_id": 3},
                {"resource_type": "expense", "id": "exp_1", "barn_id": ""}):
        assert corrections.problem(**_parts(target=bad)) == why, bad
    assert corrections.problem(**_parts(target={"resource_type": "expense", "id": "x" * 501})) == \
        "target: each part must be at most 500 characters"
    assert corrections.build(**_parts(target={"resource_type": "medication_log", "id": "log_1"}))["target"] == \
        {"resource_type": "medication_log", "id": "log_1", "barn_id": None}


def test_the_fields_are_distinct_names():
    why = "fields: needs a list of distinct names, from 1 to 50"
    for bad in ([], "dose_amount", ["dose_amount", "dose_amount"], ["dose_amount", ""], [1], None,
                [f"f{i}" for i in range(51)]):
        assert corrections.problem(**_parts("barn_age", fields=bad)) == why, bad
    assert corrections.problem(**_parts("barn_age", fields=["x" * 501])) == \
        "fields: a name must be at most 500 characters"
    assert corrections.problem(**_parts("barn_age", fields=[f"f{i}" for i in range(50)])) is None


def test_the_operator_is_the_signed_in_user_and_the_authority_one_of_the_known_kinds():
    for nobody in (None, {"role": "barn_manager"}, {"id": ""}):
        assert corrections.problem(**_parts(user=nobody)) == "no signed-in operator"
    assert corrections.problem(**_parts(authority=None)) == "authority: missing"
    assert corrections.problem(**_parts(authority={"kind": "owner", "ref": "x"})) == "authority: unknown kind"
    assert corrections.problem(**_parts(authority={"kind": "barn_role"})) == "authority: needs exactly kind and ref"
    assert corrections.problem(**_parts(on_behalf_of={"kind": "user"})) == \
        "on_behalf_of: needs exactly kind and id, as text"
    row = corrections.build(**_parts(on_behalf_of={"kind": "user", "id": "owner_9"}))
    # From the signed-in user, never from the caller: no email or name is copied.
    assert row["operator"] == {"user_id": "mgr_1", "role": "barn_manager", "platform_role": None,
                               "on_behalf_of": {"kind": "user", "id": "owner_9"}}
    assert row["authority"] == AS_MANAGER
    assert corrections.build(**_parts())["operator"] == {"user_id": "mgr_1", "role": "barn_manager",
                                                          "platform_role": None}


def test_a_retry_key_and_an_audit_action_id_are_text_when_given():
    for name in ("retry_key", "audit_action_id"):
        for bad in ("", " ", 5, "x" * 501, ["k"]):
            assert corrections.problem(**_parts(**{name: bad})) == f"{name}: must be text of at most 500 characters"
        assert corrections.problem(**_parts(**{name: "k" * 500})) is None
        assert corrections.problem(**_parts(**{name: None})) is None


def test_a_refusal_names_the_part_never_the_value():
    why = corrections.problem(**_parts(authority={"kind": "kind-from-the-caller", "ref": "ref-from-the-caller"}))
    assert why == "authority: unknown kind"
    marker = "value-from-the-caller"
    for over in ({"kind": marker}, {"target": {"resource_type": marker, "id": marker, "horse": marker}},
                 {"fields": [marker, marker]}, {"before": {marker: marker}}, {"after": {"dose_amount": {marker}}},
                 {"reason": {"text": marker * 200}}, {"reason": {marker: marker}},
                 {"authority": {"kind": marker, "ref": marker}}, {"on_behalf_of": {"kind": marker}},
                 {"retry_key": marker * 100}, {"audit_action_id": marker * 100}):
        found = corrections.problem(**_parts(**over))
        assert found and marker not in found, (over, found)
    refused = corrections.CorrectionRecordInvalid(why)
    assert refused.status_code == 503 and refused.why == why
    assert refused.detail == {
        "code": "correction_record_invalid", "why": why,
        "message": "The record of this correction was incomplete, so the correction wasn't saved."}
    with pytest.raises(corrections.CorrectionRecordInvalid) as caught:
        corrections.build(**_parts(reason=None))
    assert caught.value.why == "reason: missing"


def test_a_record_has_one_shape_and_keeps_its_own_copies(monkeypatch):
    monkeypatch.setattr(corrections, "_now", lambda: datetime(2026, 12, 19, 12, 0, tzinfo=timezone.utc))
    parts = _parts("expense", retry_key="seen-1", audit_action_id="act_1")
    token = audit_correlation_var.set("req-made-by-the-server")
    try:
        row = corrections.build(**parts)
    finally:
        audit_correlation_var.reset(token)
    assert row == {"id": row["id"], "kind": "expense",
                   "target": {"resource_type": "expense", "id": "exp_1", "barn_id": "barn_1"},
                   "fields": ["amount", "vendor"], "before": {"amount": 40, "vendor": "Feed Co"},
                   "after": {"amount": 45.5, "vendor": "Feed Co."}, "reason": REASON,
                   "operator": {"user_id": "mgr_1", "role": "barn_manager", "platform_role": None},
                   "authority": AS_MANAGER, "at": "2026-12-19T12:00:00+00:00",
                   "correlation_id": "req-made-by-the-server", "retry_key": "seen-1", "audit_action_id": "act_1"}
    assert isinstance(row["id"], str) and len(row["id"]) == 32
    parts["after"]["amount"] = 999
    parts["fields"].append("notes")
    parts["reason"]["text"] = "changed afterwards"
    assert row["after"]["amount"] == 45.5 and row["fields"] == ["amount", "vendor"]
    assert row["reason"] == REASON
    # Outside a request there is no correlation id; another record has another id.
    other = corrections.build(**_parts("expense"))
    assert other["correlation_id"] is None and other["retry_key"] is None and other["audit_action_id"] is None
    assert other["id"] != row["id"]


def test_the_audit_row_can_name_the_record():
    row = corrections.build(**_parts("care_task_outcome"))
    ref = corrections.audit_reference(row)
    assert ref == {"resource_type": "correction_record", "id": row["id"], "fields": ["outcome", "progress"]}
    assert audit.context_problem({"authority": AS_MANAGER, "after": ref}, MANAGER) is None


# ---------------------------------------------------------------------------
# The store
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("value", [None, "", "guardian_terms", "audit_context_x"])
def test_with_the_switch_off_nothing_is_read_checked_or_written(monkeypatch, value):
    if value is None:
        monkeypatch.delenv("IDENTITY_FEATURES", raising=False)
    else:
        monkeypatch.setenv("IDENTITY_FEATURES", value)
    assert corrections.enabled() is False
    broken = _parts(kind="horse", authority=None, reason=None)
    assert asyncio.run(corrections.record(_Untouched(), **broken)) is None
    assert asyncio.run(corrections.record(_Untouched(), **_parts())) is None


def test_the_switch_is_audit_context(monkeypatch):
    for value in ("audit_context", " Audit_Context ", "guardian_terms,audit_context"):
        monkeypatch.setenv("IDENTITY_FEATURES", value)
        assert corrections.enabled() is True, value
    assert corrections.enabled({"IDENTITY_FEATURES": "audit_context"}) is True
    assert corrections.enabled({}) is False


def test_a_record_that_does_not_validate_is_refused_before_the_store_is_touched(monkeypatch):
    _on(monkeypatch)
    with pytest.raises(corrections.CorrectionRecordInvalid) as caught:
        asyncio.run(corrections.record(_Untouched(), **_parts(reason=None)))
    assert caught.value.status_code == 503
    assert caught.value.detail["code"] == "correction_record_invalid" and caught.value.why == "reason: missing"


def test_two_corrections_of_one_dose_write_two_rows(monkeypatch):
    """The lead's correction to the index: dose has no retry key, so the unique index must not apply to its rows."""
    _on(monkeypatch)

    async def check(db):
        await corrections.ensure_indexes(db)   # own-database tests don't run start-up
        first = await corrections.record(db, **_parts())
        second = await corrections.record(db, **_parts(before={"dose_amount": "2.5 ml"},
                                                       after={"dose_amount": "3 ml"}))
        assert first["id"] != second["id"] and first["retry_key"] is None is second["retry_key"]
        assert await db[corrections.COLLECTION].count_documents({"kind": "dose", "target.id": "dose_1"}) == 2
        assert await db[corrections.COLLECTION].find_one({"id": first["id"]}, {"_id": 0}) == first
        assert await db[corrections.COLLECTION].find_one({"id": second["id"]}, {"_id": 0}) == second
    run_db(check)


def test_a_retried_correction_writes_one_row_and_returns_the_first(monkeypatch):
    _on(monkeypatch)

    async def check(db):
        await corrections.ensure_indexes(db)
        # The same key on another record, or for another kind, is another correction: written first here, so a retry
        # that read back by the key alone would find one of these.
        other_target = {"resource_type": "task_completion", "id": "comp_2", "barn_id": "barn_1"}
        on_other_record = await corrections.record(db, **_parts("care_task_outcome", retry_key="cc_123456",
                                                                target=other_target))
        of_other_kind = await corrections.record(db, **_parts("message", retry_key="cc_123456",
                                                              target={"resource_type": "message", "id": "comp_1"}))
        assert await db[corrections.COLLECTION].count_documents({}) == 2
        first = await corrections.record(db, **_parts("care_task_outcome", retry_key="cc_123456"))
        again = await corrections.record(db, **_parts("care_task_outcome", retry_key="cc_123456"))
        assert again == first
        assert again["id"] not in (on_other_record["id"], of_other_kind["id"])
        assert await db[corrections.COLLECTION].count_documents({}) == 3
    run_db(check)


def test_the_indexes():
    async def check(db):
        await corrections.ensure_indexes(db)
        await corrections.ensure_indexes(db)   # a second start-up changes nothing
        info = await db[corrections.COLLECTION].index_information()
        retry = info["correction_retry_key"]
        assert retry["key"] == [("kind", 1), ("target.id", 1), ("retry_key", 1)]
        assert retry["unique"] is True
        assert retry["partialFilterExpression"] == {"retry_key": {"$type": "string"}}
        assert info["correction_id"]["key"] == [("id", 1)] and info["correction_id"]["unique"] is True
        # FF-43-R004 PR 3a: the records a removed row takes with it are found by its type and id.
        assert info["correction_target"]["key"] == [("target.resource_type", 1), ("target.id", 1)]
        assert set(info) == {"_id_", "correction_id", "correction_retry_key", "correction_target"}
    run_db(check)


def test_a_record_is_written_inside_the_given_transaction(monkeypatch):
    """The lead, point 3: where a kind's store allows, the record and the change are written in one transaction."""
    _on(monkeypatch)

    async def check(db):
        if not (await db.client.admin.command("hello")).get("setName"):
            if os.environ.get("GITHUB_ACTIONS") or os.environ.get("CI"):
                pytest.fail("This test needs a MongoDB replica set; CI starts one.")
            pytest.skip("Needs a MongoDB replica set: a standalone server refuses transactions.")
        await corrections.ensure_indexes(db)
        rows = db[corrections.COLLECTION]
        async with await db.client.start_session() as session:
            async with session.start_transaction():
                await corrections.record(db, **_parts("expense"), session=session)
                assert await rows.count_documents({}) == 0   # not seen outside the transaction
                await session.abort_transaction()
        assert await rows.count_documents({}) == 0
        async with await db.client.start_session() as session:
            async with session.start_transaction():
                kept = await corrections.record(db, **_parts("expense", retry_key="seen-1"), session=session)
        assert await rows.find_one({}, {"_id": 0}) == kept
        # Inside a transaction a repeated retry key is the caller's to settle: the server has already ended the
        # transaction, so the duplicate is raised, not read back.
        with pytest.raises(DuplicateKeyError):
            async with await db.client.start_session() as session:
                async with session.start_transaction():
                    await corrections.record(db, **_parts("expense", retry_key="seen-1"), session=session)
        assert await rows.count_documents({}) == 1
    run_db(check)


SECRET = "value-from-the-store"
DUPLICATE = 'E11000 duplicate key error dup key: { kind: "dose", target.id: "dose_1", retry_key: "%s" }' % SECRET


class _Rows:
    """A collection whose insert fails with ``error``; its read-back returns ``existing`` or fails with
    ``read_error``."""

    def __init__(self, error, existing=None, read_error=None):
        self.error, self.existing, self.read_error = error, existing, read_error
        self.sessions = []

    async def insert_one(self, row, session=None):
        self.sessions.append(session)
        raise self.error

    async def find_one(self, query, projection=None, session=None):
        self.sessions.append(session)
        if self.read_error is not None:
            raise self.read_error
        return self.existing


class _Store:
    def __init__(self, rows):
        self.rows = rows

    def __getitem__(self, name):
        assert name == corrections.COLLECTION
        return self.rows


def test_a_store_that_fails_is_refused_as_unavailable(monkeypatch, caplog):
    _on(monkeypatch)
    Rows, Store = _Rows, _Store
    for rows, parts in ((Rows(PyMongoError("synthetic store failure")), _parts()),
                        # Not a PyMongoError: the driver refuses a document past the limit before sending it.
                        (Rows(DocumentTooLarge("synthetic document too large")), _parts()),
                        # A repeated key whose first row isn't there to read back, or can't be read.
                        (Rows(DuplicateKeyError(DUPLICATE)), _parts(retry_key="k1")),
                        (Rows(DuplicateKeyError(DUPLICATE), read_error=PyMongoError("synthetic read of " + SECRET)),
                         _parts(retry_key="k1")),
                        # A duplicate with no retry key: there is no first row of this correction to return, whatever
                        # another row says.
                        (Rows(DuplicateKeyError(DUPLICATE), existing={"id": "another correction"}),
                         _parts())):
        caplog.clear()
        with pytest.raises(corrections.CorrectionRecordUnavailable) as caught:
            asyncio.run(corrections.record(Store(rows), **parts))
        assert caught.value.status_code == 503
        assert caught.value.detail == {"code": "correction_record_unavailable",
                                       "message": "The record of this correction could not be stored."}
        # The store's own error is kept as the cause. The failure is logged with the kind and the error's class,
        # never a value: no traceback, whose messages can carry a duplicate key's values.
        assert isinstance(caught.value.__cause__, (PyMongoError, DocumentTooLarge))
        logged = [r for r in caplog.records if r.name == "core.corrections" and r.levelname == "ERROR"]
        assert len(logged) == 1 and "kind=dose" in logged[0].getMessage()
        assert logged[0].exc_info is None and not logged[0].exc_text
        assert REASON["text"] not in logged[0].getMessage() and SECRET not in logged[0].getMessage()


class _Session:
    def __init__(self, in_transaction):
        self.in_transaction = in_transaction


def test_inside_a_transaction_the_stores_error_is_raised_unchanged(monkeypatch):
    """The review: wrapping it would drop its labels, and with_transaction retries only an error labelled
    TransientTransactionError (a primary stepping down, say). barn_age already corrects inside with_transaction."""
    _on(monkeypatch)
    transient = PyMongoError("synthetic step-down")
    transient._add_error_label("TransientTransactionError")
    with pytest.raises(PyMongoError) as caught:
        asyncio.run(corrections.record(_Store(_Rows(transient)), **_parts(), session=_Session(True)))
    assert caught.value is transient and caught.value.has_error_label("TransientTransactionError")
    # A session with no transaction open has nothing for the server to have ended: it is refused as without one, and a
    # repeated key is read back through that session.
    with pytest.raises(corrections.CorrectionRecordUnavailable):
        asyncio.run(corrections.record(_Store(_Rows(PyMongoError("synthetic"))), **_parts(), session=_Session(False)))
    plain = _Session(False)
    first = corrections.build(**_parts(retry_key="k1"))
    rows = _Rows(DuplicateKeyError("synthetic duplicate"), existing=dict(first))
    assert asyncio.run(corrections.record(_Store(rows), **_parts(retry_key="k1"), session=plain)) == first
    assert rows.sessions == [plain, plain]


def test_a_refusal_is_logged_with_the_part_never_a_value(monkeypatch, caplog):
    _on(monkeypatch)
    with pytest.raises(corrections.CorrectionRecordInvalid):
        asyncio.run(corrections.record(_Untouched(), **_parts(reason={"text": "x" * 2000})))
    [logged] = [r for r in caplog.records if r.name == "core.corrections" and r.levelname == "ERROR"]
    assert "reason: at most 1000 characters" in logged.getMessage() and "x" * 50 not in logged.getMessage()


def test_a_reused_retry_key_on_another_correction_is_refused_and_writes_nothing(monkeypatch):
    """The review: both kinds with retry keys refuse a key reused for different content (409), so the record does too,
    rather than hand back another correction's row for this one's audit row to name."""
    _on(monkeypatch)
    other = {"id": "staff_2", "role": "barn_staff", "platform_role": None}

    async def check(db):
        await corrections.ensure_indexes(db)
        first = await corrections.record(db, **_parts("care_task_outcome", retry_key="cc_123456",
                                                      audit_action_id="act_1"))
        # The same correction again, from a retried request: its own first row, whatever the new request's ids.
        assert await corrections.record(db, **_parts("care_task_outcome", retry_key="cc_123456",
                                                     audit_action_id="act_2")) == first
        target = TARGETS["care_task_outcome"][0]
        for over in ({"user": other}, {"after": {"outcome": "skipped", "progress": False}},
                     {"reason": {"text": "Another reason"}}, {"authority": {"kind": "barn_role", "ref": "trainer"}},
                     {"target": {**target, "barn_id": "barn_2"}},
                     {"on_behalf_of": {"kind": "user", "id": "owner_9"}},
                     # Equal in Python, but not the same value: true is not 1.
                     {"after": {"outcome": "partial", "progress": 1}}):
            with pytest.raises(corrections.CorrectionRetryKeyReused) as caught:
                await corrections.record(db, **_parts("care_task_outcome", retry_key="cc_123456", **over))
            assert caught.value.status_code == 409, over
            assert caught.value.detail == {
                "code": "correction_retry_key_reused",
                "message": "This retry key was already used for a different correction, so nothing was stored."}
        assert await db[corrections.COLLECTION].find({}, {"_id": 0}).to_list(None) == [first]
        # A dose corrects three types of record: the same id and key on another type is another correction.
        dose = await corrections.record(db, **_parts(retry_key="d_1"))
        with pytest.raises(corrections.CorrectionRetryKeyReused):
            await corrections.record(db, **_parts(retry_key="d_1", target={**dose["target"],
                                                                            "resource_type": "medication_log"}))
        # Names only: a date of birth's record with one more field is another correction.
        age = await corrections.record(db, **_parts("barn_age", retry_key="ba_1"))
        with pytest.raises(corrections.CorrectionRetryKeyReused):
            await corrections.record(db, **_parts("barn_age", retry_key="ba_1", fields=["birthdate", "minor_status"]))
        assert await db[corrections.COLLECTION].count_documents({"kind": "barn_age"}) == 1
        assert await corrections.record(db, **_parts("barn_age", retry_key="ba_1")) == age
    run_db(check)


def test_a_retry_of_a_value_the_store_changes_on_the_way_in_is_still_the_same_correction(monkeypatch):
    """What comes back from the store isn't always what went in: a NaN is never equal to itself, a time loses its
    microseconds and its zone, a pair comes back as a list. None of that makes a retry another correction."""
    _on(monkeypatch)
    odd = {"dose_amount": math.nan, "given_at": datetime(2026, 12, 19, 8, 30, 0, 123456, tzinfo=timezone.utc),
           "pair": (1, 2)}
    parts = _parts(before=dict(odd, dose_amount=1.5), after=odd, fields=["dose_amount", "given_at", "pair"],
                   retry_key="dose-retry-1")

    async def check(db):
        await corrections.ensure_indexes(db)
        await corrections.record(db, **parts)
        again = await corrections.record(db, **parts)
        assert again["retry_key"] == "dose-retry-1" and math.isnan(again["after"]["dose_amount"])
        assert await db[corrections.COLLECTION].count_documents({}) == 1
    run_db(check)


# ---------------------------------------------------------------------------
# Start-up, deletion and the clean-ups
# ---------------------------------------------------------------------------

def test_an_index_that_cant_be_made_is_logged_and_skips_nothing_else():
    """The real start-up handler, every dependency stubbed (test_dunning_test_environment's probe). The step is its own,
    like the guardian agreements' before it: nothing writes the store yet, so a failure skips no other step and fails
    no block readiness reads."""
    from .test_dunning_test_environment import _Probe

    async def fails(database):
        raise RuntimeError("synthetic correction_records index failure")

    async def go():
        probe = _Probe("true", False, core_modules={"corrections": SimpleNamespace(ensure_indexes=fails)})
        try:
            await probe.start_handlers()
            assert len(probe.errors) == 1 and "correction_records" in probe.errors[0]
            assert "guardian_terms" in probe.dependency_calls and "templates" in probe.dependency_calls
            assert ("minor_safety", True) in probe.index_results
            assert probe.runtime.snapshot()["index_blocks_failed"] == []
        finally:
            await probe.cleanup()
    asyncio.run(go())


# What removes rows of a type whose correction records follow it (corrections.FOLLOWS), by the collection's name: a
# Motor call on the collection, or the editor's exact removal (core.transition_editor_commands.delete_many).
_REMOVAL = re.compile(
    r"""\.(?P<attr>\w+)\.(?:delete_one|delete_many|find_one_and_delete)\("""
    r"""|\[\s*["'](?P<key>\w+)["']\s*\]\.(?:delete_one|delete_many|find_one_and_delete)\("""
    r"""|delete_many\(\s*db\s*,\s*["'](?P<named>\w+)["']""")
_REPO = Path(__file__).resolve().parents[2]
# Where the scan looks: the app, its scripts, and the repository's own scripts.
_SCANNED = ("backend/core", "backend/routes", "backend/scripts", "scripts")
# The passes that remove such rows by name. Each must call corrections.forget.
# Since the clinical archive (#2298) the old barn's removal archives its medication logs and deletes none, so no pass
# by name removes a FOLLOWS collection: their records go with them through the retention job's clinical pass.
_KNOWN_REMOVERS: set = set()
# The one remover that takes rows of any collection without naming it, so the scan can't see it: the sample-barn
# teardown, which removes a whole sample barn. Since PR 3b it takes the records of the types it sweeps
# (teardown.CORRECTED_TYPES), and since PR 3e those of the tagged riders and accounts it removes
# (teardown.TAGGED_TARGETS, test_sample_barn_teardown.py), none of them in FOLLOWS.
_GENERIC_REMOVERS = {"backend/scripts/sample_barn/teardown.py"}


def _function(tree, name):
    [found] = [n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name == name]
    return found


def _removals():
    """(file, innermost function) for each removal by name of a FOLLOWS collection where the scan looks."""
    found = set()
    for root in _SCANNED:
        for path in sorted((_REPO / root).rglob("*.py")):
            text = path.read_text()
            functions = [(node.lineno, node.end_lineno, node.name) for node in ast.walk(ast.parse(text))
                         if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))]
            for match in _REMOVAL.finditer(text):
                if (match.group("attr") or match.group("key") or match.group("named")) not in corrections.FOLLOWS:
                    continue
                line = text.count("\n", 0, match.start()) + 1
                inside = [f for f in functions if f[0] <= line <= f[1]]
                name = min(inside, key=lambda f: f[1] - f[0])[2] if inside else "<module>"
                found.add((path.relative_to(_REPO).as_posix(), name))
    return found


def test_every_pass_that_removes_a_corrected_record_takes_its_correction_records():
    """Replaces test_no_deletion_or_clean_up_names_the_collection (PR 2), as the lead asked (#2125 7869538269; #1672
    7880609029, item 3; #2132 review 6428668774): a record goes when the record it corrects goes, so a pass that
    removes rows of a type in FOLLOWS without calling corrections.forget fails here."""
    # By name, in the app and its scripts: only the known passes, and each calls forget.
    assert _removals() == _KNOWN_REMOVERS
    for rel, name in sorted(_KNOWN_REMOVERS):
        assert "corrections.forget(" in ast.unparse(_function(ast.parse((_REPO / rel).read_text()), name)), name
    # The retention job removes such rows only through _purge_collection, which takes each one's records first.
    purged = (set(retention.SOFT_DELETE_COLLECTIONS) | set(retention.LEGAL_RECORD_COLLECTIONS)
              | set(retention.CLINICAL_RECORD_COLLECTIONS))
    # medication_logs since the clinical archive (#2298): the old barn's removal archives them, and the clinical pass
    # purges them, with their records, seven years on.
    assert purged & set(corrections.FOLLOWS) == {"expenses", "medication_administration_logs", "medication_logs"}
    assert "corrections.forget(" in inspect.getsource(retention._purge_collection)
    other = (set(retention.DELETED_ACCOUNT_COLLECTIONS) | set(retention.RIDER_HEALTH_PERSON_COLLECTIONS)
             | set(retention.ABANDONED_UPLOAD_COLLECTIONS))
    assert not other & set(corrections.FOLLOWS)
    for rel in _GENERIC_REMOVERS:
        assert (_REPO / rel).exists(), rel
    # Account deletion is unchanged, as in the test this replaces: a record stays as its kind's own history does.
    assert corrections.COLLECTION not in account_lifecycle.deletion_rows()
    assert corrections.COLLECTION not in account_lifecycle._other_collections()
    assert corrections.COLLECTION not in purged | other


def test_deleting_the_operator_or_the_person_corrected_and_the_later_clean_up_keep_the_records(monkeypatch):
    from datetime import timedelta

    async def quiet(**kwargs):
        return None
    monkeypatch.setattr("core.audit.record", quiet)

    async def no_purge(db_, user_id, *, at):
        return {}
    monkeypatch.setattr("core.rider_health.purge_for_account", no_purge)
    past = (datetime.now(timezone.utc) - timedelta(days=retention.DELETED_ACCOUNT_PURGE_DAYS + 1)).isoformat()
    made = {"id": "cr_dose", "kind": "dose",
            "target": {"resource_type": "medication_administration_log", "id": "dose_9", "barn_id": "barn-dg"},
            "fields": ["dose_amount"], "before": {"dose_amount": "5 ml"}, "after": {"dose_amount": "2.5 ml"},
            "reason": {"text": "Wrong syringe"}, "operator": {"user_id": "dg-staff", "role": "barn_staff",
                                                             "platform_role": None},
            "authority": {"kind": "barn_role", "ref": "barn_staff"}, "at": past, "correlation_id": None,
            "retry_key": None, "audit_action_id": None}
    about = {**made, "id": "cr_birthdate", "kind": "birthdate",
             "target": {"resource_type": "user", "id": "dg-rider", "barn_id": "barn-dg"}, "fields": ["birthdate"],
             "before": None, "after": None, "reason": {"text": "Passport checked"},
             "operator": {"user_id": "support-1", "role": "admin", "platform_role": "support"},
             "authority": {"kind": "platform_role", "ref": "support"}}

    async def check(db):
        await db[corrections.COLLECTION].insert_many([dict(made), dict(about)])
        # The dose record's row is still there, so its record isn't one a run finds left behind (PR 3g).
        await db.medication_administration_logs.insert_one({"id": "dose_9", "barn_id": "barn-dg"})
        for uid in ("dg-staff", "dg-rider"):
            await db.users.insert_one({"id": uid, "email": f"{uid}@example.test", "full_name": "Synthetic Person",
                                       "role": "rider", "barn_id": "barn-dg", "account_status": "active"})
            person = await db.users.find_one({"id": uid}, {"_id": 0})
            await account_lifecycle.anonymize_and_deactivate_user(db, person, performed_by=person)
            await db.users.update_one({"id": uid}, {"$set": {"deleted_at": past}})
        await retention.run_retention_job(db, apply=True, trigger="admin",
                                          actor={"id": "support-1", "role": "super_admin", "full_name": "Support"})
        assert await db.users.count_documents({"retention_purged_at": {"$exists": True}}) == 2
        assert await db[corrections.COLLECTION].find({}, {"_id": 0}).sort("id", 1).to_list(None) == [about, made]
    run_db(check)
