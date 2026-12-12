"""Remove the sample barn: every tagged row in every collection, and the
files those rows point at. Nothing else.

The teardown selects by the tag alone (``tags.TAG_FILTER``). It never selects
by name, email, barn or any other look: a row that only looks like a sample
row is not a sample row. It does not read the seed's version either, so rows
left by an older seed go too.

Files first, rows second: a file is found through its row, so the row must
still be there when the file is removed.

Uses the plain (blocking) database driver so it runs the same from the script
and from a test, and leaves no trace of its own: it writes no audit row.
"""
from __future__ import annotations

from typing import Any, Callable, Dict, Iterable, List, Mapping, Optional

from scripts.sample_barn.tags import TAG_FILTER

#: Fields a row uses to point at a stored file. A tagged row holding one of
#: these names a file the seed uploaded.
STORAGE_KEY_FIELDS = ("storage_key", "document_key")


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


def teardown(database, *, delete_file: Optional[Callable[[str], Any]] = None,
             dry_run: bool = False) -> Dict[str, Any]:
    """Remove every tagged row from ``database`` and every file those rows
    name. Returns what was removed: ``{"rows": {collection: count}, "files":
    count, "files_failed": count}``. With ``dry_run`` nothing is removed and
    the counts say what would be.

    ``delete_file`` is called with each storage key before the rows go. A file
    that cannot be removed is counted in ``files_failed`` and its row is kept,
    so a later run can find the file again.
    """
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
    return {"rows": rows, "files": len(keys) if dry_run else removed_files, "files_failed": len(kept_keys)}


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
