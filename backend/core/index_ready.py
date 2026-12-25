"""Which indexes this process has already built, so a write that needs one asks MongoDB once, not every time (G-100).

A module takes its set from ``cache()`` and keeps the database handle itself in it, never ``id(db)``. Two handles are
equal when they name the same database on clients given the same seed list and replica set, whichever client made them,
so one database is one entry; two spellings of one server make two entries, which costs only one more build. A handle
is never collected while a set holds it, so its id can't pass to another database. An id can: with ``id(db)`` keys a
new database counted as indexed with no index built.

No cache can see an index, collection or database dropped under it. Production never drops one; tests do, so conftest
forgets every set around each test (``forget_all``). A test that drops one and goes on using that database, through any
handle or client, calls ``forget_all`` itself.
"""
from __future__ import annotations

from typing import List, Set

_ALL: List[Set] = []


def cache() -> Set:
    """A new, empty set of database handles whose indexes are built, forgotten with every other by ``forget_all``."""
    ready: Set = set()
    _ALL.append(ready)
    return ready


def forget_all() -> None:
    """Forget every index this process remembers building, in every module's set."""
    for ready in _ALL:
        ready.clear()
