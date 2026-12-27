"""Which indexes this process has already built, so a write that needs one asks MongoDB once, not every time (G-100).

A module that takes its set from ``cache()`` keeps the database handle itself in it, never ``id(db)``. Two Motor
database handles are equal when the second is an instance of the first's Motor class, both name the same database, and
their clients have the same sorted seed list (for an SRV URL, the hosts it resolved to), replica set name, SRV host and
SRV service name. Other client options don't count. So handles to one database from clients built with the same URL
and keyword options are one entry, unless it is an SRV URL: its clients may resolve different hosts, or pick different
ones with srvMaxHosts. Two spellings of one server, or two SRV clients with different hosts, make two entries, which
costs one more build. A handle is never collected while a set holds it, so its id can't pass to another
database. With ``id(db)`` keys, a database that takes a collected handle's id counts as indexed with no index built.

Only sets made by ``cache()`` are registered here; a set a module makes for itself is not. No set can see an index,
collection or database dropped under it. No production code drops the indexes the registered sets hold, or their
collections; tests do, so conftest forgets every registered set before each test (``forget_all``). A test that drops
one of those indexes and then goes on using that database clears the sets itself.
"""
from __future__ import annotations

from typing import List, Set

_ALL: List[Set] = []


def cache() -> Set:
    """A new, empty set of database handles whose indexes are built, registered so ``forget_all`` empties it."""
    ready: Set = set()
    _ALL.append(ready)
    return ready


def forget_all() -> None:
    """Empty every set made by ``cache()``. A set a module made for itself is left as it is."""
    for ready in _ALL:
        ready.clear()
