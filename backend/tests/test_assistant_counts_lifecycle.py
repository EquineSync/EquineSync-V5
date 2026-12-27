"""The in-app AI assistant's daily counts follow the person's account, and expire (FD-2026-12-18-01, step 1c).

core/assistant/counters keeps, for each person and each barn, each UTC day, how many questions were asked and what they
cost: numbers only. Decided on 20 Dec 2026: they are kept 90 days after the day they count. So:

* the account export lists the person's own days, oldest first, with the counts only (never the document's id, kind or
  user id), never another person's and never their barn's; with none there is no section and the note does not name
  them;
* deleting the account removes the person's days and leaves every other person's and every barn's; a removal that fails
  is stamped and finished by the hourly pass, which still runs with a hold in place and keeps a held person's days; a
  legal hold on one of their days stops the deletion;
* the retention job removes every count, a person's or a barn's, on the first run dated 90 days after its day, keeps
  one a day younger, removes nothing in a dry run, and keeps what a hold covers.

Counts are written through the counters' own reserve and record, never seeded, with the counters' clock pinned in each
test body. Real MongoDB.
"""
from __future__ import annotations

import asyncio
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

from core import account_lifecycle as al
from core import retention
from core.assistant import counters
from core.assistant.counters import Spent
from core.mongo import mongo_client_kwargs

BARN = "barn-adc"
ASKER = {"id": "u-adc-asker", "role": "barn_owner", "barn_id": BARN, "minor_status": "adult",
         "email": "asker-adc@example.test", "full_name": "Synthetic Asker"}
PEER = {**ASKER, "id": "u-adc-peer", "email": "peer-adc@example.test", "full_name": "Synthetic Peer"}
PLATFORM = {"id": "u-adc-platform", "role": "admin", "platform_role": "super_admin"}
DAY_ONE = datetime(2026, 12, 20, 15, 0, tzinfo=timezone.utc)
DAY_TWO = DAY_ONE + timedelta(days=1)
ONE_QUESTION = 4 * 1000 + 20 * 200   # 1,000 tokens in and 200 out at Opus 5.5's prices, in millionths of a dollar
NOT_EXPORTED = {"id", "kind", "user_id", "barn_id"}


@pytest.fixture
def on_mongo(mongo_url, _require_mongo, monkeypatch):
    from motor.motor_asyncio import AsyncIOMotorClient

    async def quiet(**kwargs):
        return None
    monkeypatch.setattr("core.audit.record", quiet)

    async def no_purge(db_, user_id, *, at):
        return {}
    monkeypatch.setattr("core.rider_health.purge_for_account", no_purge)
    monkeypatch.setattr(counters, "_INDEXED", set())

    def run(scenario):
        async def go():
            client = AsyncIOMotorClient(mongo_url, serverSelectionTimeoutMS=5000, **mongo_client_kwargs(mongo_url))
            db = client["es_adc_" + uuid.uuid4().hex]
            try:
                await db.barns.insert_one({"id": BARN, "name": "Willow", "status": "active",
                                           "timezone": "America/Chicago"})
                for person in (ASKER, PEER):
                    await db.users.insert_one({**person, "account_status": "active"})
                await scenario(db)
            finally:
                await client.drop_database(db.name)
                client.close()
        asyncio.run(go())
    return run


@pytest.fixture
def audited(on_mongo, monkeypatch):
    """The audit rows written, in place of on_mongo's silent stand-in."""
    rows = []

    async def keep(**kwargs):
        rows.append(kwargs)
    monkeypatch.setattr("core.audit.record", keep)
    return rows


def asker(monkeypatch):
    """ask(db, person, at): one question through the counters' own reserve and record, at a pinned time."""
    async def ask(db, person, at):
        monkeypatch.setattr(counters, "now_utc", lambda: at)
        reservation = await counters.reserve(db, user_id=person["id"], barn_id=person["barn_id"])
        spent = Spent()
        spent.add(SimpleNamespace(input_tokens=1000, output_tokens=200, cache_read_input_tokens=0,
                                  cache_creation_input_tokens=0))
        await counters.record(db, reservation, spent)
    return ask


async def ask_refused_and_unanswered(db, monkeypatch, person, at):
    """Two more questions: one the provider refused, and one whose request failed with its usage unknown, so the day
    carries every field counters.record can write."""
    monkeypatch.setattr(counters, "now_utc", lambda: at)
    refused, spent = await counters.reserve(db, user_id=person["id"], barn_id=person["barn_id"]), Spent()
    spent.add(SimpleNamespace(input_tokens=1000, output_tokens=200, cache_read_input_tokens=0,
                              cache_creation_input_tokens=0))
    await counters.record(db, refused, spent, refusal="cyber")
    unanswered, spent = await counters.reserve(db, user_id=person["id"], barn_id=person["barn_id"]), Spent()
    spent.sending(1000, 200)
    await counters.record(db, unanswered, spent)


async def ask_some(db, ask):
    """The asker: two questions on day two, then one on day one; the peer, one on day one."""
    await ask(db, ASKER, DAY_TWO)
    await ask(db, ASKER, DAY_TWO)
    await ask(db, ASKER, DAY_ONE)
    await ask(db, PEER, DAY_ONE)


async def user_row(db, person):
    return await db.users.find_one({"id": person["id"]}, {"_id": 0})


async def questions(db):
    return {row["id"]: row["questions"] async for row in db[counters.COLLECTION].find({}, {"_id": 0})}


BARN_DAYS = {counters.barn_key(BARN, "2026-12-20"): 2, counters.barn_key(BARN, "2026-12-21"): 2}
PEER_DAY = {counters.person_key(PEER["id"], "2026-12-20"): 1}


# ---- the export -------------------------------------------------------------------------------------------------------

def test_the_export_lists_the_persons_own_days_oldest_first_with_the_counts_only(on_mongo, monkeypatch):
    ask = asker(monkeypatch)

    async def scenario(db):
        await ask_some(db, ask)
        await ask_refused_and_unanswered(db, monkeypatch, ASKER, DAY_TWO)
        out = await al.export_user_data(db, await user_row(db, ASKER))
        rows = out["assistant_daily_counts"]
        assert [(r["day"], r["questions"]) for r in rows] == [("2026-12-20", 1), ("2026-12-21", 4)]
        # Every field the counters store for the person is exported, except what identifies the document; the day
        # holds every field record() writes, so a name left out of counters.EXPORT_FIELDS fails here.
        stored = await db[counters.COLLECTION].find_one({"id": counters.person_key(ASKER["id"], "2026-12-21")},
                                                         {"_id": 0})
        assert {"refusals", "unknown_usage_requests", "unknown_usage_ceiling_microdollars"} <= set(stored), stored
        assert set(rows[1]) == set(stored) - NOT_EXPORTED, (sorted(rows[1]), sorted(stored))
        assert not any(set(r) & NOT_EXPORTED for r in rows), rows
        assert (rows[1]["provider_responses"], rows[1]["input_tokens"], rows[1]["output_tokens"]) == (3, 3000, 600)
        assert rows[1]["cost_microdollars"] == 3 * ONE_QUESTION
        assert (rows[1]["refusals"], rows[1]["unknown_usage_requests"]) == ({"cyber": 1}, 1)
        assert rows[1]["unknown_usage_ceiling_microdollars"] == counters.ceiling_microdollars(1000, 200)
        assert out["cut_off"]["assistant_daily_counts"] is False
        assert "your daily counts of questions to the AI assistant" in out["note"]
        # The peer's export holds the peer's one day; the barn's counts are in no one's.
        theirs = (await al.export_user_data(db, await user_row(db, PEER)))["assistant_daily_counts"]
        assert [(r["day"], r["questions"]) for r in theirs] == [("2026-12-20", 1)]
    on_mongo(scenario)


def test_with_no_counts_there_is_no_section_and_the_note_does_not_name_them(on_mongo, monkeypatch):
    ask = asker(monkeypatch)

    async def scenario(db):
        await ask(db, PEER, DAY_ONE)   # someone else in the same barn asked
        out = await al.export_user_data(db, await user_row(db, ASKER))
        assert "assistant_daily_counts" not in out
        assert out["cut_off"]["assistant_daily_counts"] is False
        assert "AI assistant" not in out["note"]
    on_mongo(scenario)


def test_a_cut_off_export_says_so_and_keeps_the_oldest_days(on_mongo, monkeypatch):
    ask = asker(monkeypatch)
    monkeypatch.setattr(al, "EXPORT_CAP", 1)

    async def scenario(db):
        await ask_some(db, ask)
        out = await al.export_user_data(db, await user_row(db, ASKER))
        assert out["cut_off"]["assistant_daily_counts"] is True
        assert [r["day"] for r in out["assistant_daily_counts"]] == ["2026-12-20"]
    on_mongo(scenario)


# ---- deleting the account ---------------------------------------------------------------------------------------------

def test_deleting_the_account_removes_its_days_and_no_one_elses(on_mongo, monkeypatch):
    ask = asker(monkeypatch)

    async def scenario(db):
        await ask_some(db, ask)
        await al.anonymize_and_deactivate_user(db, await user_row(db, ASKER), performed_by=ASKER)
        assert await questions(db) == {**BARN_DAYS, **PEER_DAY}
        row = await user_row(db, ASKER)
        assert row["account_status"] == "deleted" and not row.get("deletion_cleanup_incomplete")
        assert "assistant_daily_counts" not in await al.export_user_data(db, row)
    on_mongo(scenario)


def test_the_deletion_page_and_the_lists_behind_it_name_the_counts():
    removed = next(s for s in al.DELETION_PREVIEW if s["kind"] == "removed")["items"]
    assert "Your daily counts of questions you asked the AI assistant, if you used it." in removed
    assert al._PERSONAL_LIST_STEPS[al.ASSISTANT_COUNTS_STEP] == counters.COLLECTION
    assert al._list_field(al.ASSISTANT_COUNTS_STEP) == "user_id"
    assert al.deletion_rows()[counters.COLLECTION] == ("user_id",)


class _FailingCounts:
    """The real database, except that removing assistant counts fails."""

    def __init__(self, real):
        self._real = real

    def __getitem__(self, name):
        return self._real[name]

    def __getattr__(self, name):
        real = getattr(self._real, name)
        if name != counters.COLLECTION:
            return real

        class _Failing:
            async def delete_many(self, *args, **kwargs):
                raise RuntimeError("synthetic database failure")

            def __getattr__(self, attr):
                return getattr(real, attr)
        return _Failing()


def test_a_failed_removal_is_stamped_and_finished_by_the_hourly_pass(on_mongo, monkeypatch):
    ask = asker(monkeypatch)

    async def scenario(db):
        await ask_some(db, ask)
        await al.anonymize_and_deactivate_user(_FailingCounts(db), await user_row(db, ASKER), performed_by=ASKER)
        stamped = await user_row(db, ASKER)
        assert stamped["account_status"] == "deleted"
        assert stamped["deletion_cleanup_incomplete"] == [al.ASSISTANT_COUNTS_STEP]
        assert len(await questions(db)) == 5

        dry = await al.finish_removals_of_deleted_accounts(db, apply=False)
        assert dry["accounts"] == 1 and dry["removed"] == 0 and len(await questions(db)) == 5
        done = await al.finish_removals_of_deleted_accounts(db)
        assert done["accounts"] == 1 and done["removed"] == 2 and done["failed"] == 0
        assert await questions(db) == {**BARN_DAYS, **PEER_DAY}
        assert not (await user_row(db, ASKER)).get("deletion_cleanup_incomplete")

        # A question racing the deletion, counted after it with no step stamped, goes on the next pass too.
        await ask(db, ASKER, DAY_TWO)
        assert (await al.finish_removals_of_deleted_accounts(db))["removed"] == 1
        assert counters.person_key(ASKER["id"], "2026-12-21") not in await questions(db)
    on_mongo(scenario)


def test_with_a_hold_in_place_the_hourly_pass_still_runs_and_keeps_only_a_held_persons_days(on_mongo, monkeypatch):
    """held_account_ids refuses a collection the deletion does not know (HoldsUnreadable), so with any hold in place a
    personal list the deletion does not name would stop every retry. The counts are named (deletion_rows)."""
    ask = asker(monkeypatch)

    async def scenario(db):
        await ask_some(db, ask)
        await retention.place_legal_hold(db, reference="Notice synthetic 1", reason="Unrelated barn",
                                         scope={"barn_id": "barn-elsewhere"}, placed_by=PLATFORM)
        for person in (ASKER, PEER):
            await al.anonymize_and_deactivate_user(_FailingCounts(db), await user_row(db, person),
                                                   performed_by=person)
        hold = await retention.place_legal_hold(db, reference="Notice synthetic 2", reason="About the peer",
                                                scope={"user_id": PEER["id"]}, placed_by=PLATFORM)
        done = await al.finish_removals_of_deleted_accounts(db)
        assert done["failed"] == 0 and done["held"] == 1 and done["removed"] == 2
        assert await questions(db) == {**BARN_DAYS, **PEER_DAY}   # the held peer's day stays

        await retention.lift_legal_hold(db, hold["id"], lifted_by=PLATFORM, note="Synthetic lift")
        assert (await al.finish_removals_of_deleted_accounts(db))["removed"] == 1
        assert await questions(db) == BARN_DAYS
    on_mongo(scenario)


def test_a_hold_on_one_of_their_days_stops_the_deletion_and_one_on_the_barns_day_does_not(on_mongo, monkeypatch):
    ask = asker(monkeypatch)

    async def scenario(db):
        await ask_some(db, ask)
        before = await questions(db)
        theirs = await retention.place_legal_hold(
            db, reference="Notice synthetic 3", reason="One day of theirs",
            scope={"record_id": counters.person_key(ASKER["id"], "2026-12-20")}, placed_by=PLATFORM)
        with pytest.raises(al.AccountDeletionHeld):
            await al.anonymize_and_deactivate_user(db, await user_row(db, ASKER), performed_by=ASKER)
        assert await questions(db) == before and (await user_row(db, ASKER))["account_status"] == "active"

        await retention.lift_legal_hold(db, theirs["id"], lifted_by=PLATFORM, note="Synthetic lift")
        await retention.place_legal_hold(db, reference="Notice synthetic 4", reason="One day of the barn's",
                                         scope={"record_id": counters.barn_key(BARN, "2026-12-20")}, placed_by=PLATFORM)
        await al.anonymize_and_deactivate_user(db, await user_row(db, ASKER), performed_by=ASKER)
        assert await questions(db) == {**BARN_DAYS, **PEER_DAY}
    on_mongo(scenario)


# ---- the retention job ------------------------------------------------------------------------------------------------

def test_the_policy_names_the_window_and_the_collection():
    assert retention.ASSISTANT_COUNT_RETENTION_DAYS == 90
    assert retention.ASSISTANT_COUNT_COLLECTIONS == {counters.COLLECTION: "day"}
    assert retention.policy()["assistant_count_retention_days"] == 90
    assert retention.policy()["assistant_count_collections"] == {counters.COLLECTION: "day"}


def test_the_register_and_the_job_guide_say_what_the_code_does():
    """No test reads the retention tables against core/retention.py row by row, so the rows for the counts are held to
    the code here: the collection, the 90 days and the day they count from, and the audit row's count without ids (the
    runs below read the pass by its name)."""
    docs = Path(__file__).resolve().parents[2] / "docs"
    register = next(line for line in (docs / "SERVICE_PROVIDER_REGISTER.md").read_text(encoding="utf-8").splitlines()
                    if line.startswith("| In-app AI assistant daily counts"))
    assert f"`{counters.COLLECTION}`" in register
    assert f"{retention.ASSISTANT_COUNT_RETENTION_DAYS} days after the day they count" in register
    guide = next(line for line in (docs / "DATA_RETENTION_JOB.md").read_text(encoding="utf-8").splitlines()
                 if line.startswith("| AI assistant counts expired"))
    assert f"`{counters.COLLECTION}`" in guide and retention.ASSISTANT_COUNT_COLLECTIONS[counters.COLLECTION] == "day"
    assert f"{retention.ASSISTANT_COUNT_RETENTION_DAYS} days after the `day` they count" in guide
    assert f"first run dated D + {retention.ASSISTANT_COUNT_RETENTION_DAYS} days or later" in guide
    assert "gives the count, never the record ids" in guide


def _phase(run):
    return run["phases"]["assistant_counts_expired"]


def test_the_job_removes_every_count_on_the_first_run_90_days_after_its_day(on_mongo, audited, monkeypatch):
    """As docs/DATA_RETENTION_JOB.md words it: a count of day D goes on the first run dated D + 90 days or later, so a
    run a minute before that UTC midnight keeps it, and a count a day younger stays on that run. The run's audit row
    gives the count and no record id: an id names the person and the day (counters.person_key)."""
    ask = asker(monkeypatch)
    due = datetime(2027, 3, 20, 0, 0, 30, tzinfo=timezone.utc)   # 2026-12-20 + 90 days, just after UTC midnight

    async def scenario(db):
        await ask_some(db, ask)
        before = await questions(db)
        early = await retention.run_retention_job(db, apply=True, now=due - timedelta(minutes=1))
        assert _phase(early)["cutoff"] == "2026-12-19" and _phase(early)["collections"][counters.COLLECTION][
            "purged"] == 0
        dry = await retention.run_retention_job(db, apply=False, now=due)
        assert _phase(dry)["cutoff"] == "2026-12-20"
        assert _phase(dry)["collections"][counters.COLLECTION]["purged"] == 3 and await questions(db) == before

        applied = await retention.run_retention_job(db, apply=True, now=due)
        assert _phase(applied)["collections"][counters.COLLECTION]["purged"] == 3
        assert applied["totals"]["purged"] == 3
        # Day one's three rows (the asker's, the peer's and the barn's) went; day two's, a day younger, stay.
        assert await questions(db) == {counters.person_key(ASKER["id"], "2026-12-21"): 2,
                                       counters.barn_key(BARN, "2026-12-21"): 2}
        purges = [row for row in audited if row.get("action") == "retention.purged"
                  and row.get("resource_id") == counters.COLLECTION]
        assert [(row["metadata"]["count"], "record_ids" in row["metadata"]) for row in purges] == [(3, False)]
        assert not [row for row in audited if ASKER["id"] in repr(row) or PEER["id"] in repr(row)]
    on_mongo(scenario)


@pytest.mark.parametrize("scope, kept", [
    ({"user_id": ASKER["id"]}, {counters.person_key(ASKER["id"], "2026-12-20"): 1}),
    ({"barn_id": BARN}, {counters.barn_key(BARN, "2026-12-20"): 2}),
    ({"record_id": counters.person_key(PEER["id"], "2026-12-20")}, PEER_DAY),
    ({"barn_id": "barn-elsewhere", "collection": counters.COLLECTION}, {}),
], ids=["the-person", "the-barn", "one-row", "another-barn"])
def test_a_hold_keeps_what_it_covers_and_only_that(on_mongo, monkeypatch, scope, kept):
    """A person's counts carry no barn_id, so a barn hold keeps the barn's counts and not its members'."""
    ask = asker(monkeypatch)
    due = datetime(2027, 3, 20, 0, 0, 30, tzinfo=timezone.utc)

    async def scenario(db):
        await ask(db, ASKER, DAY_ONE)
        await ask(db, PEER, DAY_ONE)
        await retention.place_legal_hold(db, reference="Notice synthetic 5", reason="Synthetic", scope=scope,
                                         placed_by=PLATFORM)
        run = await retention.run_retention_job(db, apply=True, now=due)
        stats = _phase(run)["collections"][counters.COLLECTION]
        assert (stats["purged"], stats["held"]) == (3 - len(kept), len(kept))
        assert await questions(db) == kept
    on_mongo(scenario)
