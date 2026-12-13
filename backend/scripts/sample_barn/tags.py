"""The tag every sample-barn row carries, and how it gets there.

Three fields are stored on every row the seed leaves:

    sample_barn          True
    sample_barn_version  the seed's version (``scripts.sample_barn.VERSION``)
    demo_seed            True

``demo_seed`` is the marker the older demo seed uses, and the app already
knows it. ``core/recurring_revenue.py`` counts a subscription or a barn that
carries it as demo, and leaves it out of recurring revenue. The support view
shows it on a barn (``core/platform_assist.py``) and the admin portal never
lets it be edited (``routes/admin_portal/_helpers.py``). Nothing else reads
it: counts that do not ask for it (the admin dashboard's totals of barns and
accounts) include sample rows like any other.

``sample_barn`` is the field the teardown removes by (``TAG_FILTER``), and
nothing else in the app writes it.

The seed does not build rows itself: it calls the app's own routes, and those
routes write whatever rows they write (the record, its audit row, a
membership, a notice). So the tag is added where the write happens, not where
the seed asks for it. ``tagging()`` wraps the database driver's write methods
for as long as a seed run lasts:

- an insert stores the row with the tag;
- an upsert stores the tag only when it inserts (``$setOnInsert``), so a row
  that was already there is never tagged by being updated; what the insert
  hook adds to a row is stored the same way, only when the upsert inserts;
- a whole-row replace keeps the tag on a row that had it, adds it to a row
  the replace creates, and leaves an untagged row untagged.

A row that existed before the seed can therefore never gain the tag, which is
what makes "remove every tagged row" safe. A write method the wrapper does not
cover refuses to run while tagging is on, so a row cannot slip in untagged.

Removing every tagged row puts the database back only if the seed changed no
row it did not make. A route can do that on its own account (a shared counter,
a clean-up of expired rows), so each update, replace and delete is checked
first: one that reaches an untagged row is counted in ``Tally.foreign``, by
collection, and still runs. A seed run reports the count; the teardown's proof
expects none.

Only this process's writes are touched, and only writes to the one database
named when tagging starts.
"""
from __future__ import annotations

import threading
from contextlib import contextmanager
from typing import Any, Dict, Iterator, List, Mapping, MutableMapping, Optional

from scripts.sample_barn import VERSION

TAG_FIELD = "sample_barn"
VERSION_FIELD = "sample_barn_version"
EXCLUSION_FIELD = "demo_seed"

#: What the teardown removes: every row carrying the tag, whatever version.
TAG_FILTER: Dict[str, Any] = {TAG_FIELD: True}


def tag_fields() -> Dict[str, Any]:
    """The three fields, fresh each call so a caller cannot change them."""
    return {TAG_FIELD: True, VERSION_FIELD: VERSION, EXCLUSION_FIELD: True}


def is_tagged(row: Optional[Mapping[str, Any]]) -> bool:
    return bool(row) and row.get(TAG_FIELD) is True


class UncoveredWrite(RuntimeError):
    """A write the tagger cannot tag was attempted during a seed run."""


class Tally:
    """What a tagging block has seen so far, by collection: ``tagged`` rows
    stored with the tag, and ``foreign`` writes that reached a row without it
    (a row the seed did not make)."""

    def __init__(self) -> None:
        self.tagged: Dict[str, int] = {}
        self.foreign: Dict[str, int] = {}


class _State:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.database: Optional[str] = None
        self.originals: Dict[str, Any] = {}
        self.tally = Tally()
        self.on_insert: Optional[Any] = None
        self.on_update: Optional[Any] = None

    def applies(self, collection) -> bool:
        return self.database is not None and collection.database.name == self.database

    def count(self, collection, rows: int = 1) -> None:
        with self.lock:
            self.tally.tagged[collection.name] = self.tally.tagged.get(collection.name, 0) + rows

    def foreign(self, collection) -> None:
        with self.lock:
            self.tally.foreign[collection.name] = self.tally.foreign.get(collection.name, 0) + 1


_state = _State()


def _tagged_copy(document: Any, collection: Any = None) -> Dict[str, Any]:
    if not isinstance(document, MutableMapping):
        raise UncoveredWrite("only plain documents can be tagged")
    copy = {**document, **tag_fields()}
    if _state.on_insert is not None and collection is not None:
        _state.on_insert(collection.name, copy)
    return copy


def _written(update: Mapping[str, Any]) -> List[str]:
    """The fields an update's other operators write."""
    return [field for operator, fields in update.items()
            if operator != "$setOnInsert" and isinstance(fields, Mapping) for field in fields]


def _clashes(field: str, written: List[str]) -> bool:
    return any(field == other or field.startswith(other + ".") or other.startswith(field + ".") for other in written)


def _with_set_on_insert(update: Any, collection: Any = None) -> Any:
    """An update that also stores the tag if (and only if) it inserts. The
    insert hook is handed what the row would hold if it does; what the hook
    adds is stored on insert only, and never where the update writes that
    field itself."""
    if not isinstance(update, Mapping):
        raise UncoveredWrite("an upsert with a pipeline update cannot be tagged")
    on_insert = dict(update.get("$setOnInsert") or {})
    written = _written(update)
    for field, value in tag_fields().items():
        if field in written:
            raise UncoveredWrite("an update already writes a tag field")
        on_insert.setdefault(field, value)
    if _state.on_insert is not None and collection is not None:
        setting = update.get("$set")
        would_hold = {**(setting if isinstance(setting, Mapping) else {}), **on_insert}
        given = set(would_hold)
        _state.on_insert(collection.name, would_hold)
        for field in set(would_hold) - given:
            if not _clashes(field, written):
                on_insert[field] = would_hold[field]
    return {**update, "$setOnInsert": on_insert}


def _argument(args: tuple, kwargs: dict, name: str, position: int, default: Any = None) -> Any:
    if name in kwargs:
        return kwargs[name]
    return args[position] if len(args) > position else default


async def _note_foreign(collection, filter: Any, session: Any) -> bool:
    """Count a write about to reach a row that does not carry the tag. Says
    whether it does."""
    selector = {"$and": [filter or {}, {TAG_FIELD: {"$ne": True}}]}
    if await collection.find_one(selector, {"_id": 1}, session=session) is not None:
        _state.foreign(collection)
        return True
    return False


def _wrappers() -> Dict[str, Any]:
    """New versions of the async driver's write methods, by name."""
    original = _state.originals

    async def insert_one(self, document, *args, **kwargs):
        if not _state.applies(self):
            return await original["insert_one"](self, document, *args, **kwargs)
        tagged = _tagged_copy(document, self)
        result = await original["insert_one"](self, tagged, *args, **kwargs)
        document.setdefault("_id", tagged["_id"])   # the driver's contract: the caller's row gains its _id
        _state.count(self)
        return result

    async def insert_many(self, documents, *args, **kwargs):
        if not _state.applies(self):
            return await original["insert_many"](self, documents, *args, **kwargs)
        documents = list(documents)
        tagged = [_tagged_copy(document, self) for document in documents]
        result = await original["insert_many"](self, tagged, *args, **kwargs)
        for document, stored in zip(documents, tagged):
            document.setdefault("_id", stored["_id"])
        _state.count(self, len(tagged))
        return result

    def _updating(name: str, upsert_position: int):
        async def update(self, filter, update, *args, **kwargs):
            if _state.applies(self):
                foreign = await _note_foreign(self, filter, kwargs.get("session"))
                if _state.on_update is not None and not foreign:
                    # Only an update of the seed's own rows is handed over: one that reaches a row the seed
                    # did not make runs exactly as the app wrote it.
                    update = _state.on_update(self.name, update)
                if _argument(args, kwargs, "upsert", upsert_position, False):
                    update = _with_set_on_insert(update, self)
            return await original[name](self, filter, update, *args, **kwargs)
        update.__name__ = name
        return update

    def _deleting(name: str):
        async def delete(self, filter, *args, **kwargs):
            if _state.applies(self):
                await _note_foreign(self, filter, kwargs.get("session"))
            return await original[name](self, filter, *args, **kwargs)
        delete.__name__ = name
        return delete

    async def replace_one(self, filter, replacement, *args, **kwargs):
        if not _state.applies(self):
            return await original["replace_one"](self, filter, replacement, *args, **kwargs)
        session = kwargs.get("session")
        existing = await self.find_one(filter, {TAG_FIELD: 1}, session=session)
        creates = existing is None and _argument(args, kwargs, "upsert", 0, False)
        if creates or is_tagged(existing):
            replacement = _tagged_copy(replacement)
        elif existing is not None:
            _state.foreign(self)
        return await original["replace_one"](self, filter, replacement, *args, **kwargs)

    def aggregate(self, pipeline, *args, **kwargs):
        # Not a coroutine in the driver: it hands back a cursor. Only a pipeline that stores its result is a write.
        if _state.applies(self) and any(isinstance(stage, Mapping) and ("$out" in stage or "$merge" in stage)
                                        for stage in (pipeline or [])):
            raise UncoveredWrite("an aggregate that stores its result is not covered by the sample barn tagger")
        return original["aggregate"](self, pipeline, *args, **kwargs)

    def _refusing(name: str):
        async def refuse(self, *args, **kwargs):
            if _state.applies(self):
                raise UncoveredWrite(f"{name} is not covered by the sample barn tagger")
            return await original[name](self, *args, **kwargs)
        refuse.__name__ = name
        return refuse

    return {
        "insert_one": insert_one,
        "insert_many": insert_many,
        # positions count the arguments after (filter, update)
        "update_one": _updating("update_one", 0),
        "update_many": _updating("update_many", 0),
        "find_one_and_update": _updating("find_one_and_update", 2),
        "replace_one": replace_one,
        "delete_one": _deleting("delete_one"),
        "delete_many": _deleting("delete_many"),
        "find_one_and_delete": _deleting("find_one_and_delete"),
        "find_one_and_replace": _refusing("find_one_and_replace"),
        "bulk_write": _refusing("bulk_write"),
        "drop": _refusing("drop"),
        "rename": _refusing("rename"),
        "aggregate": aggregate,
    }


#: Every write method of the async driver's collection. ``tagging`` wraps each
#: one; ``tests/test_sample_barn_teardown.py`` checks the driver has no other.
WRITE_METHODS = ("insert_one", "insert_many", "update_one", "update_many", "find_one_and_update",
                 "replace_one", "delete_one", "delete_many", "find_one_and_delete",
                 "find_one_and_replace", "bulk_write", "drop", "rename", "aggregate")


@contextmanager
def tagging(database_name: str, on_insert: Optional[Any] = None, on_update: Optional[Any] = None) -> Iterator[Tally]:
    """Tag every row this process writes to ``database_name`` until the block
    ends. Yields a live ``Tally``.

    ``on_insert(collection_name, row)`` is called with each row about to be
    inserted, tag already on it, and may add to it; for an upsert it is
    handed what the row would hold if the upsert inserts. The seed uses it
    for one thing: a queued notice is claimed as it is stored
    (``sends.claim_new_notice``).

    ``on_update(collection_name, update)`` is called with each update that
    reaches only rows carrying the tag, and returns the update to run. The
    seed uses it for one thing: a notice the app's dispatcher puts back
    unfinished stays claimed (``sends.keep_notice_claim``)."""
    from motor.motor_asyncio import AsyncIOMotorCollection

    with _state.lock:
        if _state.database is not None:
            raise RuntimeError("tagging is already on")
        _state.database = database_name
        _state.tally = Tally()
        _state.on_insert = on_insert
        _state.on_update = on_update
    names: List[str] = []
    try:
        for name in WRITE_METHODS:
            _state.originals[name] = getattr(AsyncIOMotorCollection, name)
        for name, wrapper in _wrappers().items():
            setattr(AsyncIOMotorCollection, name, wrapper)
            names.append(name)
        yield _state.tally
    finally:
        for name in names:
            setattr(AsyncIOMotorCollection, name, _state.originals[name])
        with _state.lock:
            _state.database = None
            _state.originals = {}
            _state.on_insert = None
            _state.on_update = None


def tagging_is_on() -> bool:
    return _state.database is not None
