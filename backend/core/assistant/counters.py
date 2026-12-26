"""Daily question counts and what each question cost (FD-2026-12-18-01, step 1b).

Every question is reserved before anything is sent: one against the person's 30 a day and one against the barn's 300
a day, both counted by the UTC day. A reservation is one conditional upsert by a fixed id, ``{"id": key, "questions":
{"$lt": cap}}`` with ``$inc``. When the count is already at the cap the filter matches nothing and the upsert tries to
insert a second document with the same id, which the unique index on ``id`` refuses. That refusal is how a full day
is seen, so the index is made sure of before the process's first reservation (``ensure_index``), and nothing is
reserved without it.
A refused upsert can also be the first two questions of a day arriving together; the same update without upsert then
decides, now that the document exists.

The person is reserved first and released if the barn is full. A reservation keeps the day it was made on, so a
question asked before midnight UTC and answered after it is counted, released or costed on the day it was asked.
Both are released only when nothing can have been billed: no response came back and no request was left without
an answer, because the API answered each with an error status (no message, so no usage) or the failure came before a
request was sent (core/assistant/chat.billed_nothing). A request that timed out once sent (a read or write timeout),
or lost its connection once in use, or met a status that is a timeout by another name (408, 499, 504), has usage
nobody knows,
so the question counts, and a ceiling on that request's cost is recorded beside the measured cost
(``unknown_usage_requests``, ``unknown_usage_ceiling_microdollars``): the day's spend is at most the two together.
A refusal or a stop at the token limit counts: tokens were spent. Tokens and their cost are added to both documents
after the call, with the refusal's category (never its text) when the model declined.

Step 1c: a person's own documents (``kind`` "person", the only ones with a ``user_id``) are in their account export
(``export_view``) and are removed when their account is deleted (core/account_lifecycle). Every document, a person's
or a barn's, is removed by the retention job 90 days after the ``day`` it counts (core/retention,
ASSISTANT_COUNT_RETENTION_DAYS).

Step 1d: ``remaining`` reads what a person may still ask today without reserving anything, for the chat screen.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, time, timedelta, timezone
from decimal import ROUND_CEILING, Decimal
from typing import Optional, Tuple

from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError

COLLECTION = "assistant_daily_counts"
INDEX_NAME = "assistant_daily_counts_id_unique"
PERSON_DAILY = 30
BARN_DAILY = 300

# Claude Opus 5.5, standard tier, US dollars per million tokens. Checked 2026-12-19 against Anthropic's pricing page
# (platform.claude.com/docs/en/about-claude/pricing). Cache writes are 5-minute writes: 1.25 times input.
PRICES_CHECKED = "2026-12-19"
PRICE_PER_MILLION = {"input": Decimal("4.00"), "output": Decimal("20.00"), "cache_read": Decimal("0.20"),
                     "cache_write": Decimal("5.00")}

_CATEGORY = re.compile(r"[a-z_]{1,40}")


class DailyLimit(Exception):
    def __init__(self, whose: str, resets_at: str):
        super().__init__(whose)
        self.whose, self.resets_at = whose, resets_at


@dataclass(frozen=True)
class Reservation:
    person: str
    barn: str
    day: str
    questions_left: int
    resets_at: str


@dataclass
class Spent:
    """What one question spent, summed over its provider calls. ``responses`` counts the calls that came back.
    ``in_flight`` is the request sent and not yet answered, as ceilings on its (input, output) tokens: it is cleared
    when a response comes back, or when its failure cannot have been billed (core/assistant/chat.billed_nothing).
    Left set after a failure, that request's usage is unknown and the question counts (``nothing_billed``)."""
    responses: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0
    in_flight: Optional[Tuple[int, int]] = None

    def sending(self, input_ceiling: int, output_ceiling: int) -> None:
        self.in_flight = (int(input_ceiling), int(output_ceiling))

    def no_usage(self) -> None:
        """The request in flight failed in a way nothing can have been billed for."""
        self.in_flight = None

    @property
    def nothing_billed(self) -> bool:
        return self.responses == 0 and self.in_flight is None

    def add(self, usage) -> None:
        self.in_flight = None
        self.responses += 1
        self.input_tokens += int(getattr(usage, "input_tokens", 0) or 0)
        self.output_tokens += int(getattr(usage, "output_tokens", 0) or 0)
        self.cache_read_tokens += int(getattr(usage, "cache_read_input_tokens", 0) or 0)
        self.cache_write_tokens += int(getattr(usage, "cache_creation_input_tokens", 0) or 0)


def now_utc() -> datetime:
    return datetime.now(timezone.utc)


def day_of(now: datetime) -> str:
    return now.astimezone(timezone.utc).date().isoformat()


def resets_at(now: datetime) -> str:
    """The next UTC midnight; the screen shows it in the person's own time."""
    tomorrow = now.astimezone(timezone.utc).date() + timedelta(days=1)
    return datetime.combine(tomorrow, time(0, 0), tzinfo=timezone.utc).isoformat()


def person_key(user_id: str, day: str) -> str:
    return f"person:{user_id}:{day}"


def barn_key(barn_id: str, day: str) -> str:
    return f"barn:{barn_id}:{day}"


def cost_microdollars(spent: Spent) -> int:
    """Dollars per million tokens is millionths of a dollar per token; rounded up to a whole millionth."""
    total = (PRICE_PER_MILLION["input"] * spent.input_tokens + PRICE_PER_MILLION["output"] * spent.output_tokens
             + PRICE_PER_MILLION["cache_read"] * spent.cache_read_tokens
             + PRICE_PER_MILLION["cache_write"] * spent.cache_write_tokens)
    return int(total.to_integral_value(rounding=ROUND_CEILING))


def ceiling_microdollars(input_tokens: int, output_tokens: int) -> int:
    """A ceiling on one request's cost when its usage is unknown: every input token at the dearest input price (a
    cache write) and every output token the request allowed."""
    total = PRICE_PER_MILLION["cache_write"] * input_tokens + PRICE_PER_MILLION["output"] * output_tokens
    return int(total.to_integral_value(rounding=ROUND_CEILING))


# What a person's export shows of each of their days: the counts, never the document's id or kind (which only repeat
# the day and the person).
EXPORT_FIELDS = ("day", "questions", "provider_responses", "input_tokens", "output_tokens", "cache_read_tokens",
                 "cache_write_tokens", "cost_microdollars", "unknown_usage_requests",
                 "unknown_usage_ceiling_microdollars", "refusals", "created_at")


def export_view(row: dict) -> dict:
    return {field: row[field] for field in EXPORT_FIELDS if field in row}


def refusal_category(value) -> str:
    return value if isinstance(value, str) and _CATEGORY.fullmatch(value) else "unspecified"


_INDEXED: set = set()   # the databases (by name) whose index this process has made sure of


async def ensure_index(db) -> None:
    """The unique index a reservation depends on, made sure of once per process and database, after which it is
    remembered, so a busy barn pays no create_index round trip a question. A failure is not remembered: the next
    reservation asks again. A collection dropped under a running process gets its index back at the first
    reservation after that process restarts (start-up does not make it)."""
    if db.name in _INDEXED:
        return
    await db[COLLECTION].create_index("id", unique=True, name=INDEX_NAME)
    _INDEXED.add(db.name)


async def take(db, key: str, cap: int, fields: dict):
    """One reservation against ``cap``: the document after it, or None when the day is full."""
    collection = db[COLLECTION]
    try:
        return await collection.find_one_and_update(
            {"id": key, "questions": {"$lt": cap}}, {"$inc": {"questions": 1}, "$setOnInsert": fields},
            upsert=True, return_document=ReturnDocument.AFTER, projection={"_id": 0, "questions": 1})
    except DuplicateKeyError:
        return await collection.find_one_and_update(
            {"id": key, "questions": {"$lt": cap}}, {"$inc": {"questions": 1}},
            return_document=ReturnDocument.AFTER, projection={"_id": 0, "questions": 1})


async def give_back(db, key: str) -> None:
    await db[COLLECTION].update_one({"id": key, "questions": {"$gt": 0}}, {"$inc": {"questions": -1}})


async def reserve(db, *, user_id: str, barn_id: str) -> Reservation:
    """One question for this person in this barn, today (UTC); DailyLimit when either is full."""
    await ensure_index(db)
    now = now_utc()
    day, resets = day_of(now), resets_at(now)
    stamp = now.isoformat()
    mine, barns = person_key(user_id, day), barn_key(barn_id, day)
    person = await take(db, mine, PERSON_DAILY, {"kind": "person", "user_id": user_id, "day": day, "created_at": stamp})
    if person is None:
        raise DailyLimit("person", resets)
    try:
        barn = await take(db, barns, BARN_DAILY, {"kind": "barn", "barn_id": barn_id, "day": day, "created_at": stamp})
    except BaseException:
        await give_back(db, mine)
        raise
    if barn is None:
        await give_back(db, mine)
        raise DailyLimit("barn", resets)
    left = min(PERSON_DAILY - person["questions"], BARN_DAILY - barn["questions"])
    return Reservation(person=mine, barn=barns, day=day, questions_left=max(left, 0), resets_at=resets)


@dataclass(frozen=True)
class Remaining:
    questions_left: int
    resets_at: str


async def remaining(db, *, user_id: str, barn_id: str) -> Remaining:
    """What this person may still ask in this barn today (UTC), read and never reserved (step 1d, the chat screen's
    availability): the smaller of what is left of the person's day and of the barn's, never below 0; a day with no
    document has all of it. The same number ``reserve`` answers after a question, read before one. Questions in
    flight are counted, as reserve counts them; a question answered with nothing billed is given back by then."""
    now = now_utc()
    day = day_of(now)
    mine, barns = person_key(user_id, day), barn_key(barn_id, day)
    rows = await db[COLLECTION].find({"id": {"$in": [mine, barns]}}, {"_id": 0, "id": 1, "questions": 1}).to_list(2)
    used = {row["id"]: int(row.get("questions") or 0) for row in rows}
    left = min(PERSON_DAILY - used.get(mine, 0), BARN_DAILY - used.get(barns, 0))
    return Remaining(questions_left=max(left, 0), resets_at=resets_at(now))


async def release(db, reservation: Reservation) -> None:
    for key in (reservation.person, reservation.barn):
        await give_back(db, key)


async def record(db, reservation: Reservation, spent: Spent, *, refusal=None) -> None:
    added = {"provider_responses": spent.responses, "input_tokens": spent.input_tokens,
             "output_tokens": spent.output_tokens, "cache_read_tokens": spent.cache_read_tokens,
             "cache_write_tokens": spent.cache_write_tokens, "cost_microdollars": cost_microdollars(spent)}
    if spent.in_flight is not None:
        added["unknown_usage_requests"] = 1
        added["unknown_usage_ceiling_microdollars"] = ceiling_microdollars(*spent.in_flight)
    if refusal is not None:
        added[f"refusals.{refusal_category(refusal)}"] = 1
    for key in (reservation.person, reservation.barn):
        await db[COLLECTION].update_one({"id": key}, {"$inc": added})
