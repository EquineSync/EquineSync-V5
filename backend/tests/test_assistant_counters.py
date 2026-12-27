"""The in-app AI assistant's daily counts, step 1b (FD-2026-12-18-01; core/assistant/counters).

A reservation is one conditional upsert by a fixed id, and a full day is seen only through the unique index on
``id``. The tests make that index themselves where they test the raw write (start-up is not what makes it), show
what the write does without it, and race two reservations at 29 of 30. The counters' clock is pinned in every test
body; nothing here reads the time in a test id or a skip condition.
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from pymongo.errors import DuplicateKeyError

from core.assistant import counters
from core.assistant.counters import Spent

MIDNIGHT = datetime(2026, 12, 21, 0, 0, tzinfo=timezone.utc)
BEFORE, AFTER = MIDNIGHT - timedelta(seconds=1), MIDNIGHT + timedelta(seconds=1)


@pytest.fixture
def counts(client, isolated_app_database):
    """The sync handle on the app's database, its counts collection emptied (the conftest keeps its indexes)."""
    return isolated_app_database[counters.COLLECTION]


@pytest.fixture(autouse=True)
def _no_index_remembered(monkeypatch):
    """Each test starts with no database remembered as indexed (``counters.ensure_index``), since some drop the
    index; the process's own memory is put back afterwards."""
    monkeypatch.setattr(counters, "_INDEXED", set())


def _on_app_loop(client, make):
    """Run a coroutine on the app's own event loop, against the app's database client (core.db)."""
    from core.db import db as app_db

    async def go():
        return await make(app_db)
    return client.portal.call(go)


def _pin(monkeypatch, at):
    clock = {"at": at}
    monkeypatch.setattr(counters, "now_utc", lambda: clock["at"])
    return clock


def _questions(counts):
    return {doc["id"]: doc["questions"] for doc in counts.find({}, {"_id": 0})}


def test_the_raw_conditional_write_stops_at_the_cap_with_the_unique_index(client, counts):
    """With the index (made here): thirty reservations, then None; one document."""
    counts.drop_indexes()
    counts.create_index("id", unique=True, name=counters.INDEX_NAME)   # its own name, so a later ensure_index is a no-op
    taken = [_on_app_loop(client, lambda db: counters.take(db, "person:p:2026-12-20", 30, {"kind": "person"}))
             for _ in range(31)]
    assert [t and t["questions"] for t in taken] == list(range(1, 31)) + [None]
    assert counts.count_documents({}) == 1


def test_without_the_unique_index_the_same_write_adds_a_second_document(client, counts):
    """Why reserve makes sure of the index first: without it, the upsert at the cap inserts another document."""
    counts.drop_indexes()
    counts.insert_one({"id": "person:p:2026-12-20", "questions": 30})
    _on_app_loop(client, lambda db: counters.take(db, "person:p:2026-12-20", 30, {"kind": "person"}))
    assert counts.count_documents({"id": "person:p:2026-12-20"}) == 2


def test_reserve_makes_sure_of_the_unique_index_before_it_counts(client, counts, monkeypatch):
    counts.drop_indexes()
    _pin(monkeypatch, BEFORE)
    _on_app_loop(client, lambda db: counters.reserve(db, user_id="p", barn_id="b"))
    index = counts.index_information()[counters.INDEX_NAME]
    assert index["key"] == [("id", 1)] and index["unique"] is True


def test_two_questions_at_29_of_30_exactly_one_is_reserved(client, counts, monkeypatch):
    """The race: both at once against the person's 29th; one reserves the 30th, the other is the full day."""
    _pin(monkeypatch, BEFORE)
    counts.create_index("id", unique=True, name=counters.INDEX_NAME)
    person = counters.person_key("p", "2026-12-20")
    counts.insert_one({"id": person, "questions": 29})

    async def both(db):
        return await asyncio.gather(counters.reserve(db, user_id="p", barn_id="b"),
                                    counters.reserve(db, user_id="p", barn_id="b"), return_exceptions=True)
    outcomes = _on_app_loop(client, both)
    reserved = [o for o in outcomes if isinstance(o, counters.Reservation)]
    full = [o for o in outcomes if isinstance(o, counters.DailyLimit)]
    assert (len(reserved), len(full)) == (1, 1), outcomes
    assert full[0].whose == "person" and reserved[0].questions_left == 0
    assert _questions(counts) == {person: 30, counters.barn_key("b", "2026-12-20"): 1}


def test_the_first_two_questions_of_a_day_together_are_both_reserved(client, counts, monkeypatch):
    """No document yet, two questions at once: both are counted, whether or not their upserts meet. The next test
    makes them meet every time."""
    _pin(monkeypatch, BEFORE)

    async def both(db):
        await counters.ensure_index(db)
        return await asyncio.gather(*[counters.reserve(db, user_id="p", barn_id="b") for _ in range(2)])
    outcomes = _on_app_loop(client, both)
    assert sorted(o.questions_left for o in outcomes) == [28, 29]
    assert _questions(counts) == {counters.person_key("p", "2026-12-20"): 2, counters.barn_key("b", "2026-12-20"): 2}


class _Beaten:
    """A collection whose first upsert is beaten by another request's: that request's insert lands first, then this
    one gets the DuplicateKeyError the unique index raises, as when the first two questions of a day meet."""

    def __init__(self, real):
        self.real, self.beaten = real, False

    async def find_one_and_update(self, filter, update, upsert=False, **options):
        if upsert and not self.beaten:
            self.beaten = True
            await self.real.insert_one({"id": filter["id"], "questions": 1})
            raise DuplicateKeyError("E11000 duplicate key error: the other request inserted first")
        return await self.real.find_one_and_update(filter, update, upsert=upsert, **options)


def test_an_upsert_beaten_by_another_first_question_is_counted_by_the_plain_update(client, counts):
    """Every time, not only when two requests happen to meet: the refused upsert is followed by the plain update,
    which counts this question on the other request's document."""
    key = counters.person_key("p", "2026-12-20")

    async def beaten(db):
        await counters.ensure_index(db)
        collection = _Beaten(db[counters.COLLECTION])
        doc = await counters.take({counters.COLLECTION: collection}, key, counters.PERSON_DAILY, {"person": "p"})
        return collection.beaten, doc
    was_beaten, doc = _on_app_loop(client, beaten)
    assert was_beaten and doc == {"questions": 2}
    assert _questions(counts) == {key: 2}


def test_a_full_barn_gives_the_persons_question_back(client, counts, monkeypatch):
    _pin(monkeypatch, BEFORE)
    counts.create_index("id", unique=True, name=counters.INDEX_NAME)
    counts.insert_one({"id": counters.barn_key("b", "2026-12-20"), "questions": counters.BARN_DAILY})
    with pytest.raises(counters.DailyLimit) as full:
        _on_app_loop(client, lambda db: counters.reserve(db, user_id="p", barn_id="b"))
    assert full.value.whose == "barn" and full.value.resets_at == MIDNIGHT.isoformat()
    assert _questions(counts)[counters.person_key("p", "2026-12-20")] == 0


def test_a_question_across_midnight_stays_on_the_day_it_was_asked(client, counts, monkeypatch):
    """Reserved at 23:59:59 UTC; released and costed after midnight on that day's documents. The new day starts
    empty, so a person full yesterday may ask again."""
    clock = _pin(monkeypatch, BEFORE)
    counts.create_index("id", unique=True, name=counters.INDEX_NAME)
    counts.insert_one({"id": counters.person_key("full", "2026-12-20"), "questions": counters.PERSON_DAILY})
    first = _on_app_loop(client, lambda db: counters.reserve(db, user_id="p", barn_id="b"))
    second = _on_app_loop(client, lambda db: counters.reserve(db, user_id="p", barn_id="b"))
    assert (first.day, first.resets_at) == ("2026-12-20", MIDNIGHT.isoformat())
    clock["at"] = AFTER
    _on_app_loop(client, lambda db: counters.release(db, first))
    spent = Spent(responses=1, input_tokens=10)
    _on_app_loop(client, lambda db: counters.record(db, second, spent))
    assert _questions(counts) == {counters.person_key("full", "2026-12-20"): 30, counters.person_key("p", "2026-12-20"): 1,
                                  counters.barn_key("b", "2026-12-20"): 1}
    assert counts.find_one({"id": counters.person_key("p", "2026-12-20")})["input_tokens"] == 10
    again = _on_app_loop(client, lambda db: counters.reserve(db, user_id="full", barn_id="b"))
    assert again.day == "2026-12-21" and again.resets_at == (MIDNIGHT + timedelta(days=1)).isoformat()


def test_the_day_is_the_utc_day_whatever_the_offset():
    late_in_denver = datetime(2026, 12, 20, 18, 30, tzinfo=timezone(timedelta(hours=-7)))   # 01:30 UTC on the 21st
    assert counters.day_of(late_in_denver) == "2026-12-21"
    assert counters.resets_at(late_in_denver) == "2026-12-22T00:00:00+00:00"


def test_a_release_never_goes_below_zero(client, counts):
    counts.insert_one({"id": "person:p:2026-12-20", "questions": 0})
    _on_app_loop(client, lambda db: counters.give_back(db, "person:p:2026-12-20"))
    assert _questions(counts) == {"person:p:2026-12-20": 0}


def test_the_cost_uses_the_checked_prices_rounded_up_to_a_millionth():
    assert counters.PRICES_CHECKED == "2026-12-19"
    assert {k: str(v) for k, v in counters.PRICE_PER_MILLION.items()} == {
        "input": "4.00", "output": "20.00", "cache_read": "0.20", "cache_write": "5.00"}
    assert counters.PRICE_PER_MILLION["cache_write"] == counters.PRICE_PER_MILLION["input"] * 125 / 100
    spent = Spent(responses=1, input_tokens=1000, output_tokens=500, cache_read_tokens=2000, cache_write_tokens=400)
    assert counters.cost_microdollars(spent) == 4000 + 10000 + 400 + 2000
    assert counters.cost_microdollars(Spent(cache_read_tokens=1)) == 1


def test_a_refusal_category_is_kept_only_as_a_plain_name():
    assert counters.refusal_category("cyber") == "cyber"
    for odd in (None, "", "$where", "a.b", "Cyber", "x" * 41, 7):
        assert counters.refusal_category(odd) == "unspecified"


def test_the_index_is_made_sure_of_once_per_database_and_a_failure_is_not_remembered():
    """Once per process and database, so a busy barn pays no create_index round trip a question; a create that
    fails is asked for again by the next reservation."""
    made = []

    class Collection:
        def __init__(self, db):
            self.db = db

        async def create_index(self, keys, **options):
            assert (keys, options) == ("id", {"unique": True, "name": counters.INDEX_NAME})
            made.append(self.db.name)
            if self.db.name == "flaky" and made.count("flaky") == 1:
                raise ConnectionError("not reachable yet")

    class Database:
        def __init__(self, name):
            self.name = name

        def __getitem__(self, collection):
            assert collection == counters.COLLECTION
            return Collection(self)

    async def run():
        for name in ("one", "one", "two", "one"):
            await counters.ensure_index(Database(name))
        with pytest.raises(ConnectionError):
            await counters.ensure_index(Database("flaky"))
        for _ in range(2):
            await counters.ensure_index(Database("flaky"))
    asyncio.run(run())
    assert made == ["one", "two", "flaky", "flaky"]


def test_nothing_is_billed_only_with_no_response_and_no_request_left_unanswered():
    """``nothing_billed`` decides a release: a request in flight (sent, unanswered) leaves its usage unknown, until a
    response comes back or the API answers with an error status."""
    spent = Spent()
    assert spent.nothing_billed and spent.in_flight is None
    spent.sending(1000, 8000)
    assert not spent.nothing_billed and spent.in_flight == (1000, 8000)
    spent.no_usage()
    assert spent.nothing_billed
    spent.sending(1000, 8000)
    spent.add(SimpleNamespace(input_tokens=10, output_tokens=5))
    assert spent.in_flight is None and spent.responses == 1 and not spent.nothing_billed


def test_the_ceiling_prices_every_input_token_as_a_cache_write_and_every_allowed_output_token():
    assert counters.ceiling_microdollars(1000, 8000) == 5 * 1000 + 20 * 8000
    assert counters.ceiling_microdollars(1, 0) == 5 and counters.ceiling_microdollars(0, 1) == 20
