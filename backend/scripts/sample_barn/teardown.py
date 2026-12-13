"""Remove the sample barn: every tagged row in every collection, and the
files those rows point at. Nothing else.

The teardown selects by the tag alone (``tags.TAG_FILTER``). It never selects
by name, email, barn or any other look: a row that only looks like a sample
row is not a sample row. It does not read the seed's version either, so rows
left by an older seed go too.

Files first, rows second: a file is found through its row, so the row must
still be there when the file is removed.

A server that runs against the sample barn stores rows of its own for it (a
task it makes from a schedule, a session when someone signs in at capture).
Those rows carry no tag, so the teardown leaves them. It counts them instead:
the untagged rows that name a sample barn or a sample account, by collection
(``count_left``). Counts only; no id and no text of such a row is returned.

Uses the plain (blocking) database driver so it runs the same from the script
and from a test, and leaves no trace of its own: it writes no audit row.
"""
from __future__ import annotations

from typing import Any, Callable, Dict, Iterable, List, Mapping, Optional

from scripts.sample_barn.tags import TAG_FIELD, TAG_FILTER

#: Fields a row uses to point at a stored file. A tagged row holding one of
#: these names a file the seed uploaded.
STORAGE_KEY_FIELDS = ("storage_key", "document_key")

#: How a row names the barn or the account it belongs to, and the collection whose tagged rows are the sample
#: barns and the sample accounts. This is the whole of what "names a sample barn or account" means.
NAMED_BY = {"barn_id": "barns", "user_id": "users"}


def _collections(database) -> List[str]:
    return sorted(name for name in database.list_collection_names() if not name.startswith("system."))


def stored_file_keys(database) -> List[str]:
    """The storage keys held by tagged rows, in a stable order."""
    keys = set()
    for name in _collections(database):
        selector = {**TAG_FILTER, "$or": [{field: {"$type": "string"}} for field in STORAGE_KEY_FIELDS]}
        projection = {field: 1 for field in STORAGE_KEY_FIELDS}
        for row in database[name].find(selector, projection):
            for field in STORAGE_KEY_FIELDS:
                value = row.get(field)
                if isinstance(value, str) and value:
                    keys.add(value)
    return sorted(keys)


def count_tagged(database) -> Dict[str, int]:
    """Tagged rows by collection (collections with none are left out)."""
    counts: Dict[str, int] = {}
    for name in _collections(database):
        found = database[name].count_documents(dict(TAG_FILTER))
        if found:
            counts[name] = found
    return counts


def sample_ids(database) -> Dict[str, List[str]]:
    """The ids of the tagged barns and of the tagged accounts, by the field
    another row names them with. Read before the tagged rows go: afterwards
    nothing says which barns and accounts were the sample's."""
    found: Dict[str, List[str]] = {}
    for field, collection in NAMED_BY.items():
        ids = {row.get("id") for row in database[collection].find(dict(TAG_FILTER), {"id": 1})}
        found[field] = sorted(value for value in ids if isinstance(value, str) and value)
    return found


def count_left(database, ids: Optional[Mapping[str, List[str]]] = None) -> Dict[str, int]:
    """Untagged rows that name a sample barn (``barn_id``) or a sample
    account (``user_id``), by collection (collections with none are left
    out). These are rows a running server stored by itself; the teardown
    does not remove them. ``ids`` is ``sample_ids`` as read while the tagged
    rows were still there; without it the ids are read now."""
    ids = sample_ids(database) if ids is None else ids
    naming = [{field: {"$in": list(values)}} for field, values in sorted(ids.items()) if values]
    if not naming:
        return {}
    selector = {TAG_FIELD: {"$ne": True}, "$or": naming}
    counts: Dict[str, int] = {}
    for name in _collections(database):
        found = database[name].count_documents(selector)
        if found:
            counts[name] = found
    return counts


def teardown(database, *, delete_file: Optional[Callable[[str], Any]] = None,
             dry_run: bool = False) -> Dict[str, Any]:
    """Remove every tagged row from ``database`` and every file those rows
    name. Returns what was removed: ``{"rows": {collection: count}, "files":
    count, "files_failed": count, "left": {collection: count}}``. With
    ``dry_run`` nothing is removed and the counts say what would be.

    ``delete_file`` is called with each storage key before the rows go. A file
    that cannot be removed is counted in ``files_failed`` and its row is kept,
    so a later run can find the file again.

    ``left`` counts the untagged rows that name a sample barn or a sample
    account (``count_left``). They are not removed. They are counted before
    anything is: the removal does not touch them, and a count that fails
    then stops a run that has removed nothing.
    """
    left = count_left(database, sample_ids(database))
    keys = stored_file_keys(database)
    kept_keys: List[str] = []
    removed_files = 0
    if not dry_run:
        for key in keys:
            if delete_file is None:
                kept_keys.append(key)
                continue
            try:
                delete_file(key)
                removed_files += 1
            except Exception:   # the provider's error may quote a key or host: counted, never printed
                kept_keys.append(key)

    rows: Dict[str, int] = {}
    for name in _collections(database):
        selector: Dict[str, Any] = dict(TAG_FILTER)
        if kept_keys:
            selector = {"$and": [dict(TAG_FILTER),
                                 {field: {"$nin": kept_keys} for field in STORAGE_KEY_FIELDS}]}
        if dry_run:
            found = database[name].count_documents(selector)
        else:
            found = database[name].delete_many(selector).deleted_count
        if found:
            rows[name] = found
    return {"rows": rows, "files": len(keys) if dry_run else removed_files, "files_failed": len(kept_keys),
            "left": left}


def snapshot(database, *, ignore: Iterable[str] = (),
             where: Optional[Mapping[str, Any]] = None) -> Dict[str, List[Mapping[str, Any]]]:
    """Every row of every collection, by collection, sorted by ``_id``. Two
    snapshots are equal exactly when the database holds the same rows. Used by
    the teardown's proof.

    A collection with no rows is left out: a collection the seed was the
    first to write to is empty again after the teardown, and an empty
    collection holds nothing to compare.

    ``where`` narrows the snapshot to the rows it matches (the proof that a
    seed run changed no row it did not make compares the untagged rows)."""
    skipped = set(ignore)
    rows = {
        name: sorted(database[name].find(dict(where or {})), key=lambda row: repr(row.get("_id")))
        for name in _collections(database) if name not in skipped
    }
    return {name: found for name, found in rows.items() if found}
