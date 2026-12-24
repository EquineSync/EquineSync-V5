"""FF-43-R004 PR 3f: an expense correction and a Health Care Logs dose correction (dose A) write their correction
records (core/corrections.py). The lead's answers on #1672: ``cas_fields`` takes a session, with its index check run
before the transaction starts (answer 2); the record names what allowed the correction.

This part: the seams the routes use. ``cas_fields`` writes inside a caller's transaction and touches no index there;
what allowed a dose correction (barn management by role, else the person who recorded it, within the day); what allowed
an expense correction (a role that holds ``financial:write``: no delegation can grant it today); and the records
each builds from the correction its own history keeps.

Real MongoDB on a replica set, on the test's own database."""
from __future__ import annotations

import pytest
from fastapi import HTTPException

from core import corrections as records
from core import dose_corrections
from core import expense_corrections
from core import onboarding_commands as commands
from test_care_editor_recovery import run_db

BARN = "barn-1"
NOW = "2026-12-21T09:00:00+00:00"
MANAGER = {"id": "mgr-1", "role": "barn_manager", "barn_id": BARN, "platform_role": None}
OWNER = {"id": "own-1", "role": "barn_owner", "barn_id": BARN, "platform_role": None}
GROOM = {"id": "groom-1", "role": "groom", "barn_id": BARN, "platform_role": None}
TRAINER = {"id": "tr-1", "role": "trainer", "barn_id": BARN, "platform_role": None}


def _ran(work):
    out = {}

    async def check(db):
        out["value"] = await work(db)
    run_db(check)
    return out["value"]


# --- cas_fields with a session (answer 2) -------------------------------------------------------------------------

def test_with_a_session_cas_fields_writes_in_the_caller_s_transaction_and_an_abort_leaves_nothing():
    async def work(db):
        rows = db.things
        await rows.insert_one({"id": "t1", "barn_id": BARN, "v": 1})
        await commands.ensure_identity_index(rows)
        current = await rows.find_one({"id": "t1"}, {"_id": 0})
        async with await db.client.start_session() as session:
            session.start_transaction()
            await commands.cas_fields(rows, {"id": "t1", "barn_id": BARN}, current, {"v": 2}, session=session)
            inside = (await rows.find_one({"id": "t1"}, {"_id": 0}, session=session))["v"]
            await session.abort_transaction()
        after_abort = (await rows.find_one({"id": "t1"}, {"_id": 0}))["v"]
        current = await rows.find_one({"id": "t1"}, {"_id": 0})   # the version the abort left, read again
        async with await db.client.start_session() as session:
            session.start_transaction()
            await commands.cas_fields(rows, {"id": "t1", "barn_id": BARN}, current, {"v": 3}, session=session)
            await session.commit_transaction()
        return inside, after_abort, (await rows.find_one({"id": "t1"}, {"_id": 0}))["v"]
    assert _ran(work) == (2, 1, 3)


def test_with_a_session_cas_fields_reads_and_makes_no_index_inside_the_transaction():
    """An index can't be made on a collection holding rows inside a transaction, so the caller ensures it first
    (ensure_identity_index); cas_fields with a session leaves the indexes alone."""
    async def work(db):
        rows = db.unindexed
        await rows.insert_one({"id": "t1", "barn_id": BARN, "v": 1})
        current = await rows.find_one({"id": "t1"}, {"_id": 0})
        async with await db.client.start_session() as session:
            async def execute(s):
                await commands.cas_fields(rows, {"id": "t1", "barn_id": BARN}, current, {"v": 2}, session=s)
            await session.with_transaction(execute)
        indexes = await rows.index_information()
        return (await rows.find_one({"id": "t1"}, {"_id": 0}))["v"], sorted(indexes)
    assert _ran(work) == (2, ["_id_"])


def test_without_a_session_cas_fields_ensures_its_index_as_before_and_ensure_makes_it_once():
    async def work(db):
        rows = db.plain
        await rows.insert_one({"id": "t1", "barn_id": BARN, "v": 1})
        current = await rows.find_one({"id": "t1"}, {"_id": 0})
        await commands.cas_fields(rows, {"id": "t1", "barn_id": BARN}, current, {"v": 2})
        first = sorted(await rows.index_information())
        await commands.ensure_identity_index(rows)
        return first, sorted(await rows.index_information()), (await rows.find_one({"id": "t1"}, {"_id": 0}))["v"]
    first, again, value = _ran(work)
    assert len(first) == 2 and first == again and value == 2


def test_with_a_session_a_stale_write_is_refused_and_writes_nothing():
    async def work(db):
        rows = db.things
        await rows.insert_one({"id": "t1", "barn_id": BARN, "v": 1})
        await commands.ensure_identity_index(rows)
        stale = {"id": "t1", "barn_id": BARN, "v": 0}
        refused = None
        async with await db.client.start_session() as session:
            async def execute(s):
                await commands.cas_fields(rows, {"id": "t1", "barn_id": BARN}, stale, {"v": 2}, session=s)
            try:
                await session.with_transaction(execute)
            except commands.FieldConflict as error:
                refused = error.status_code
        return refused, (await rows.find_one({"id": "t1"}, {"_id": 0}))["v"]
    assert _ran(work) == (409, 1)


def test_with_a_session_cas_fields_inserts_in_the_caller_s_transaction_and_an_abort_leaves_nothing():
    async def work(db):
        rows = db.things
        await commands.ensure_identity_index(rows)
        async with await db.client.start_session() as session:
            session.start_transaction()
            await commands.cas_fields(rows, {"id": "t1", "barn_id": BARN}, None, {"v": 1}, session=session)
            inside = await rows.count_documents({"id": "t1"}, session=session)
            await session.abort_transaction()
        after_abort = await rows.count_documents({"id": "t1"})
        async with await db.client.start_session() as session:
            session.start_transaction()
            await commands.cas_fields(rows, {"id": "t2", "barn_id": BARN}, None, {"v": 1}, session=session)
            await session.commit_transaction()
        return inside, after_abort, await rows.count_documents({"id": "t2"})
    assert _ran(work) == (1, 0, 1)


# --- what allowed a dose correction --------------------------------------------------------------------------------

@pytest.mark.parametrize("user, recorded_by, expected", [
    (MANAGER, "groom-1", {"kind": "barn_role", "ref": "barn_manager"}),
    (OWNER, "groom-1", {"kind": "barn_role", "ref": "barn_owner"}),
    (GROOM, "groom-1", {"kind": "self", "ref": "groom-1"}),
    (MANAGER, "mgr-1", {"kind": "barn_role", "ref": "barn_manager"}),   # management first, as the check reads it
    (TRAINER, "tr-1", {"kind": "self", "ref": "tr-1"}),   # a trainer isn't barn management
], ids=["manager", "owner", "recorder", "manager-who-recorded", "trainer-who-recorded"])
def test_a_dose_correction_is_allowed_by_management_or_by_its_recorder(user, recorded_by, expected):
    assert dose_corrections.authority(user, recorded_by=recorded_by) == expected


def test_a_dose_correction_by_someone_who_neither_manages_nor_recorded_it_names_nothing_and_is_refused():
    try:
        named = dose_corrections.authority(GROOM, recorded_by="someone-else")
    except HTTPException as refused:
        named = (refused.status_code, refused.detail)
    assert named == (403, dose_corrections.NOT_YOURS)


# --- what allowed an expense correction (answer 7) -----------------------------------------------------------------

def _people_and_delegations(db, capability):
    """Two current delegators and one who left; delegations to the groom, one of each way a row can fail to count, and
    two that count (``dlg_b`` first by id)."""
    from datetime import datetime, timedelta, timezone
    now = datetime.now(timezone.utc)
    current = {"barn_id": BARN, "account_status": "active", "role_status": "active"}
    people = [{"id": "mgr-1", "role": "barn_manager", **current}, {"id": "mgr-2", "role": "barn_manager", **current},
              {"id": "gone-1", "role": "barn_manager", **current, "account_status": "closed"},
              {"id": "groom-1", "role": "groom", **current}]

    def row(dlg_id, **over):
        return {"id": dlg_id, "barn_id": BARN, "from_user_id": "mgr-1", "to_user_id": "groom-1", "status": "active",
                "capabilities": [capability], "starts_at": (now - timedelta(hours=1)).isoformat(),
                "ends_at": (now + timedelta(days=1)).isoformat(), **over}
    rows = [row("dlg_a_ended", status="ended"),
            row("dlg_a_future", starts_at=(now + timedelta(hours=1)).isoformat()),
            row("dlg_a_expired", ends_at=(now - timedelta(minutes=1)).isoformat()),
            row("dlg_a_other_barn", barn_id="x"), row("dlg_a_other_user", to_user_id="someone"),
            row("dlg_a_left", from_user_id="gone-1"), row("dlg_a_other_capability", capabilities=["staff:read"]),
            row("dlg_c"), row("dlg_b", from_user_id="mgr-2")]
    return people, rows


def test_the_delegation_granting_a_capability_is_the_first_by_id_the_session_would_read():
    async def work(db):
        from core import delegation
        people, rows = _people_and_delegations(db, "health:write")
        await db.users.insert_many(people)
        await db[delegation.COLLECTION].insert_many(rows)
        found = await delegation.delegation_granting(db, GROOM, "health:write")
        return found["id"], sorted(await delegation.active_delegated_capabilities(db, GROOM))
    assert _ran(work) == ("dlg_b", ["health:write", "staff:read"])


def test_the_delegation_lookup_raises_when_the_store_cannot_answer():
    """A store that can't answer never reads as "no delegation": the error is raised before anything is written, never
    a refusal as if the person held nothing by delegation."""
    import asyncio

    from pymongo.errors import ServerSelectionTimeoutError

    from core import delegation

    class Down:
        def __getitem__(self, _name):
            return self

        def find(self, *_args, **_kwargs):
            return self

        async def to_list(self, _length):
            raise ServerSelectionTimeoutError("synthetic: no server")
    try:
        found = asyncio.run(delegation.delegation_granting(Down(), GROOM, "health:write"))
    except ServerSelectionTimeoutError:
        found = "raised"
    assert found == "raised"


@pytest.mark.parametrize("user", [MANAGER, OWNER, {**MANAGER, "id": "adm-1", "role": "admin"}],
                         ids=["manager", "owner", "admin"])
def test_an_expense_correction_by_a_role_holding_financial_write_is_recorded_by_that_role(user):
    assert _ran(lambda db: expense_corrections.authority(db, user)) == {"kind": "barn_role", "ref": user["role"]}


@pytest.mark.parametrize("user", [GROOM, TRAINER, {**GROOM, "delegated_capabilities": ["financial:write"]}],
                         ids=["groom", "trainer", "a-delegated-capability"])
def test_an_expense_correction_by_anyone_else_is_refused_when_no_delegation_grants_it(user):
    """Anyone without the role is named by the active delegation granting financial:write, looked up as the session
    reads delegations (answer 7). None can grant it today (core/delegation.DELEGABLE_CAPABILITIES), so even a stored
    row naming it isn't one, and the correction is refused before anything is written."""
    async def work(db):
        from core import delegation
        people, rows = _people_and_delegations(db, "financial:write")
        await db.users.insert_many(people)
        await db[delegation.COLLECTION].insert_many(rows)
        try:
            await expense_corrections.authority(db, user)
        except HTTPException as refused:
            return refused.status_code
        return "allowed"
    assert _ran(work) == 403


def test_an_expense_correction_by_a_delegate_is_named_by_its_delegation(monkeypatch):
    """Were financial:write delegable, the delegate's correction would name the first such delegation by id."""
    from core import delegation
    monkeypatch.setattr(delegation, "DELEGABLE_CAPABILITIES", (*delegation.DELEGABLE_CAPABILITIES, "financial:write"))

    async def work(db):
        people, rows = _people_and_delegations(db, "financial:write")
        await db.users.insert_many(people)
        await db[delegation.COLLECTION].insert_many(rows)
        return await expense_corrections.authority(db, GROOM)
    assert _ran(work) == {"kind": "delegation", "ref": "dlg_b"}


def test_financial_write_is_still_not_a_capability_a_delegation_can_grant():
    """The rule above leans on this: should it change, the expense authority must name the delegation instead."""
    from core import delegation, permissions
    assert "financial:write" not in delegation.DELEGABLE_CAPABILITIES
    assert set(permissions.CAPABILITIES["financial:write"]) == {"admin", "barn_owner", "barn_manager"}


# --- the records --------------------------------------------------------------------------------------------------

def _dose_row(**over):
    return {"id": "mal-1", "barn_id": BARN, "recorded_by": "groom-1", "recorded_at": NOW,
            "data": {"horse_name": "Biscuit", "medication": "Bute", "dose": "1 g", "status": "given"}, **over}


def _record_part(row, *keys):
    return {key: row[key] for key in keys}


PARTS = ("kind", "target", "fields", "before", "after", "reason", "operator", "authority", "retry_key",
         "audit_action_id")


def test_a_dose_edit_s_record_copies_the_entry_its_own_history_keeps():
    existing = _dose_row()
    data = {**existing["data"], "dose": "2 g", "notes": "Vet said 2 g"}
    entry = dose_corrections.entry(existing["data"], data, GROOM, action="corrected", reason="Typed 1 g for 2 g",
                                   at=NOW, keys=["dose", "notes"])
    record = dose_corrections.record_plan(GROOM, existing, entry, {"kind": "self", "ref": "groom-1"},
                                          audit_row_id="bae-1")
    assert _record_part(record, *PARTS) == {
        "kind": "dose", "target": {"resource_type": "medication_administration_log", "id": "mal-1", "barn_id": BARN},
        "fields": ["dose", "notes"], "before": {"dose": "1 g", "notes": None},
        "after": {"dose": "2 g", "notes": "Vet said 2 g"},
        "reason": {"text": "Typed 1 g for 2 g"},
        "operator": {"user_id": "groom-1", "role": "groom", "platform_role": None},
        "authority": {"kind": "self", "ref": "groom-1"}, "retry_key": None, "audit_action_id": "bae-1"}


def test_a_dose_archive_s_record_names_the_archive():
    existing = _dose_row()
    fields = {"archived_at": NOW}
    entry = dose_corrections.entry(existing, fields, MANAGER, action="archived", reason="Entered on the wrong horse",
                                   at=NOW, keys=["archived_at"])
    record = dose_corrections.record_plan(MANAGER, existing, entry, {"kind": "barn_role", "ref": "barn_manager"},
                                          audit_row_id="bae-2")
    assert _record_part(record, "fields", "before", "after", "reason") == {
        "fields": ["archived_at"], "before": {"archived_at": None}, "after": {"archived_at": NOW},
        "reason": {"text": "Entered on the wrong horse"}}


def test_an_expense_correction_s_record_copies_the_entry_its_own_history_keeps():
    existing = {"id": "exp-1", "barn_id": BARN, "created_at": NOW, "updated_at": NOW, "created_by": "own-1",
                "data": {"vendor": "Feed Co", "amount": 120, "category": "feed"}}
    data = {**existing["data"], "amount": 102}
    fields = expense_corrections.correction_fields(existing, data, OWNER, "Transposed digits", now=NOW)
    entry = fields["corrections"][-1]
    record = expense_corrections.record_plan(OWNER, existing, entry, {"kind": "barn_role", "ref": "barn_owner"},
                                             audit_row_id="bae-3")
    assert _record_part(record, *PARTS) == {
        "kind": "expense", "target": {"resource_type": "expense", "id": "exp-1", "barn_id": BARN},
        "fields": ["amount"], "before": {"amount": 120}, "after": {"amount": 102},
        "reason": {"text": "Transposed digits"},
        "operator": {"user_id": "own-1", "role": "barn_owner", "platform_role": None},
        "authority": {"kind": "barn_role", "ref": "barn_owner"}, "retry_key": None, "audit_action_id": "bae-3"}


def test_a_record_that_cant_be_completed_is_refused_before_anything_is_written():
    existing = _dose_row(barn_id=7)   # a barn that isn't text can't be named
    entry = dose_corrections.entry(existing["data"], {**existing["data"], "dose": "2 g"}, GROOM, action="corrected",
                                   reason="Typo", at=NOW, keys=["dose"])
    with pytest.raises(records.CorrectionRecordInvalid):
        dose_corrections.record_plan(GROOM, existing, entry, {"kind": "self", "ref": "groom-1"}, audit_row_id="bae-4")
