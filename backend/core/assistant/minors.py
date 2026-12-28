"""Young riders' rows never reach the model (FD-2026-12-18-01, "Conditions the build must meet").

Every tool result passes ``withhold`` first, before the provider guard and before ``core.ai_minor_names`` (which
still catches names in free text later, in step 1b). Each tool declares which of its fields hold a person's id and
what kind of id it is:

- ``rider``: a ``riders`` row. Kept only when the rider is known to be an adult on every record, the test
  ``core.ai_minor_names`` uses for names (``adult_rider_ids`` and ``adult_on_every_record``). A rider the reader's barn
  does not hold, or whose age is unknown, is not known to be an adult.
- ``student``: a ``student_profiles`` row, which a record may name directly (a lesson's own ``student_profile_id``
  ties it to a child's profile apart from its rider: ``core/student_profile_ties.py``). Kept only when exactly one
  profile in the reader's barn has the id, it is live (``core.rider_access.is_live_record``: not deleted, archived or
  ended) and ``minor_status_for_student`` reads it as adult.

A row is kept only when everyone in its person fields is kept. A value that is neither an id nor a list of ids is treated
as a young rider's, so a shape the filter does not know fails closed. A tool also declares which fields hold the
name of the person an id field names (``person_names``): a name with no id beside it is a person the filter cannot
check, so its row is withheld.

An answer may leave out a person its record names: a family's lesson carries no substitute and no profile tie
(``core.own_lessons.FAMILY_LESSON_FIELDS``). So a tool whose rows name people also declares the collection they are
stored in (``stored``), and each row is judged by its declared person fields in the answer and in its stored record.
Only those id and name fields are read there. A row with no stored record in the reader's barn is withheld. A name a
tool declares as no rider's (``other_names``: a lesson's trainer) is not judged here. The answer gets only the count of
rows withheld, never anything from them.
"""
from __future__ import annotations

from typing import Any, Iterable, Mapping, Optional

PERSON_KINDS = frozenset({"rider", "student"})


def _ids(value: Any):
    """The ids a person field holds, or None when its shape is unknown."""
    if value is None or value == "":
        return []
    if isinstance(value, str):
        return [value]
    if isinstance(value, list) and all(isinstance(v, str) for v in value):
        return [v for v in value if v]
    return None


def _names_someone(value: Any) -> bool:
    return value is not None and not (isinstance(value, str) and not value.strip())


async def _adult_riders(db, reader, ids: set[str]) -> set[str]:
    if not ids:
        return set()
    from core.rider_access import adult_on_every_record
    from core.tenancy import barn_filter
    from core.training_event_guardians import adult_rider_ids
    adults = await adult_rider_ids(db, reader, sorted(ids))
    riders = await db.riders.find(barn_filter(reader, {"id": {"$in": sorted(adults)}}), {"_id": 0}).to_list(None)
    return {r["id"] for r in riders if r.get("id") in adults and await adult_on_every_record(db, r)}


async def _adult_students(db, reader, ids: set[str]) -> set[str]:
    if not ids:
        return set()
    from core.minor_safety import MINOR_STATUS_ADULT, minor_status_for_student
    from core.rider_access import is_live_record   # not deleted, archived or ended, as a tie is checked when written
    from core.tenancy import barn_filter
    profiles = await db.student_profiles.find(barn_filter(reader, {"id": {"$in": sorted(ids)}}), {"_id": 0}).to_list(None)
    found: dict[str, list] = {}
    for profile in profiles:
        found.setdefault(profile.get("id"), []).append(profile)
    return {pid for pid, rows in found.items()
            if pid in ids and len(rows) == 1 and is_live_record(rows[0])
            and minor_status_for_student(rows[0]) == MINOR_STATUS_ADULT}


def _people(row: Mapping[str, Any], person_fields: Mapping[str, str], person_names: Mapping[str, str]):
    """Everyone a row names, as (kind, id) pairs, or None when it names someone the filter cannot check."""
    people = []
    for field, kind in person_fields.items():
        ids = _ids(row.get(field))
        if ids is None or kind not in PERSON_KINDS:
            return None
        people += [(kind, i) for i in ids]
    for name_field, id_field in person_names.items():
        if _names_someone(row.get(name_field)) and not _ids(row.get(id_field)):
            return None
    return people


async def _stored_records(db, reader, rows, stored: tuple[str, str], fields: Iterable[str]) -> dict[str, list]:
    """The answer's rows as they are stored in the reader's barn, by id: their person and name fields only."""
    from core.tenancy import barn_filter
    collection, id_field = stored
    ids = sorted({row[id_field] for row in rows if isinstance(row.get(id_field), str)})
    found: dict[str, list] = {}
    if ids:
        shown = {"_id": 0, id_field: 1, **{name: 1 for name in fields}}
        async for record in db[collection].find(barn_filter(reader, {id_field: {"$in": ids}}), shown):
            found.setdefault(record[id_field], []).append(record)
    return found


async def withhold(db, reader, rows: Iterable[Mapping[str, Any]], person_fields: Mapping[str, str],
                   person_names: Optional[Mapping[str, str]] = None, stored: Optional[tuple[str, str]] = None):
    """The rows naming only known adults, in order, and how many were withheld. ``stored`` is the collection the rows
    are records of and the field holding their id: with it, each row is judged by its stored record too."""
    rows, names = list(rows), person_names or {}
    records = await _stored_records(db, reader, rows, stored, [*person_fields, *names]) if stored else {}
    wanted = {kind: set() for kind in PERSON_KINDS}
    named = []
    for row in rows:
        views = [_people(row, person_fields, names)]
        if stored:
            row_id = row.get(stored[1])
            kept_as = records.get(row_id) if isinstance(row_id, str) else None
            views += [_people(record, person_fields, names) for record in kept_as] if kept_as else [None]
        people = None if any(view is None for view in views) else [person for view in views for person in view]
        named.append(people)
        for kind, person in people or ():
            wanted[kind].add(person)
    adults = {"rider": await _adult_riders(db, reader, wanted["rider"]),
              "student": await _adult_students(db, reader, wanted["student"])}
    kept = [row for row, people in zip(rows, named)
            if people is not None and all(person in adults[kind] for kind, person in people)]
    return kept, len(rows) - len(kept)
