"""The assistant's fixed tool list (FD-2026-12-18-01): the only routes the model may call.

Each tool is an existing GET route a screen already uses, named by its mounted template. The model chooses a tool
and its arguments; ``core.assistant.runner`` builds the URL from the template alone and sends it as the signed-in
person. ``check_startup`` fails closed on a tool that breaks a rule, so the list cannot drift from the routes.

A tool declares:

- ``path_params`` and ``query_params``: every argument the model may give, each with the pattern it must match.
- ``rows``: ``None`` for a single record; the key of the list in the response for a list read (``""`` when the response
  is the list itself).
- ``fields``: the only fields the model is given, per record or row.
- ``person_fields``: every field that can hold a rider's id or an account's id, with its kind
  (``core.assistant.minors``). Every tool declares it, ``{}`` when it names no one; a row is withheld unless each
  person in them is known to be an adult.
- ``stored``: the collection the rows are records of, and the field holding their id. Every tool with person fields
  declares it, so a row is also judged by the same fields of its stored record, which the answer may leave out.
- ``linked_names``: a name in ``other_names`` the model is given only when the row's stored record holds an id in the
  field named beside it.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Iterable, Mapping, Optional

# ASCII only: Python's \d and \w also match other scripts' digits and letters.
ID = r"[A-Za-z0-9_-]{1,64}"
DATE = r"[0-9]{4}-[0-9]{2}-[0-9]{2}"


@dataclass(frozen=True)
class Tool:
    name: str
    description: str
    template: str
    fields: tuple[str, ...]
    path_params: Mapping[str, str] = field(default_factory=dict)
    query_params: Mapping[str, str] = field(default_factory=dict)
    rows: Optional[str] = None
    person_fields: Optional[Mapping[str, str]] = None
    person_names: Mapping[str, str] = field(default_factory=dict)   # a name field -> the id field naming that person
    other_names: Mapping[str, str] = field(default_factory=dict)    # a name field that names no rider -> what it names
    stored: Optional[tuple[str, str]] = None                        # (collection, the rows' id field)
    linked_names: Mapping[str, str] = field(default_factory=dict)   # a name field -> the stored id field it needs
    method: str = "GET"


async def stored_records(db, reader, rows, stored: tuple[str, str], fields: Iterable[str]) -> dict[str, list]:
    """The answer's rows as they are stored in the reader's barn, by id: only the fields asked for."""
    from core.tenancy import barn_filter
    collection, id_field = stored
    ids = sorted({row[id_field] for row in rows if isinstance(row.get(id_field), str)})
    found: dict[str, list] = {}
    if ids:
        shown = {"_id": 0, id_field: 1, **{name: 1 for name in fields}}
        async for record in db[collection].find(barn_filter(reader, {id_field: {"$in": ids}}), shown):
            found.setdefault(record[id_field], []).append(record)
    return found


HORSE_FEED = Tool(
    name="horse_feed",
    description="One horse's feed plan and the barn's meals, with whether the horse is on each (the horse's Feed panel).",
    template="/api/horses/{horse_id}/feed",
    path_params={"horse_id": ID},
    fields=("horse_id", "feed_plan", "meals"),
    person_fields={},
)

LESSONS_ON_DAY = Tool(
    name="lessons_on_day",
    description=("Lessons as the lessons screen lists them for the person: barn staff get the barn's lessons on the "
                 "barn-local day given (YYYY-MM-DD); a family gets that day's lessons of the riders it may act for. "
                 "If asked who teaches a lesson that has no trainer_name, say you don't know, and never suggest a name."),
    template="/api/lessons",
    query_params={"day": DATE},
    rows="",
    fields=("id", "start_time", "start_at", "duration_min", "rider_name", "substitute_rider_name", "trainer_name",
            "horse_name", "location_name", "completed", "cancelled", "status", "outcome"),
    # A lesson names its rider, a substitute rider when one rides instead (routes/operations.py), and may be tied to
    # a student profile of its own (core/student_profile_ties.py).
    person_fields={"rider_id": "rider", "substitute_rider_id": "rider", "student_profile_id": "student"},
    person_names={"rider_name": "rider_id", "substitute_rider_name": "substitute_rider_id"},
    other_names={"trainer_name": "the lesson's trainer, barn staff", "horse_name": "a horse", "location_name": "a place"},
    # A family's rows are core.own_lessons.FAMILY_LESSON_FIELDS: its own riders' ids, no rider's name, no substitute
    # and no profile tie. The filter reads those from the stored lesson.
    stored=("lessons", "id"),
    linked_names={"trainer_name": "trainer_id"},
)

TOOLS: tuple[Tool, ...] = (HORSE_FEED, LESSONS_ON_DAY)
