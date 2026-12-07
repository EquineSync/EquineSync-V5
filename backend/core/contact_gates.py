"""FF-28-R008 PR 2: the shared participant gate, from the acting lead's Cedar decision (#1817, 7 Dec 2026).

There is one gate document per barn and person, under a unique index. Some writers change whether one person may
contact another: a send, a block, an unblock. Each writes the gates of everyone the change concerns, in sorted order,
inside the transaction that commits it. Two such transactions that share a person both write that person's gate, so
the database lets only one of them commit. The other retries whole and reads what the first committed. So whichever
commits second has seen the first:
* a block that commits first refuses the send;
* a send that commits first is kept, and the block waits on the gate.

Communications owns this module; Providers' Cedar send calls it. It decides nothing about who may contact whom, and it
has no switch of its own: each caller writes gates only where its own switch is on. A gate holds the barn, the person
and a revision count, nothing else.
"""
from __future__ import annotations

from typing import Any, Iterable, List

COLLECTION = "contact_gates"
INDEX_NAME = "contact_gates_barn_user_once"
_ID_LIMIT = 100
_indexed: set = set()


class GateUnavailable(RuntimeError):
    """Either there's no transaction to write the gate in, or the gate's index can't be made. New contact then stays
    unavailable."""


def _id(value: Any) -> bool:
    """An id as stored: a non-empty string of at most 100 characters, with no surrounding spaces."""
    return isinstance(value, str) and bool(value) and value == value.strip() and len(value) <= _ID_LIMIT


def require_transaction(session: Any) -> None:
    if session is None or getattr(session, "in_transaction", False) is not True:
        raise GateUnavailable("A contact gate is written only inside the transaction that commits the change.")


async def ensure_indexes(db) -> None:
    """Make the unique (barn, person) index, once per process and database. Call it before starting the transaction
    that touches gates: a collection made inside an open transaction fails that transaction at commit. Without the
    index, two transactions could each insert a first gate for the same person, and neither would conflict with the
    other."""
    key = getattr(db, "name", None)
    if key in _indexed:
        return
    try:
        await db[COLLECTION].create_index([("barn_id", 1), ("user_id", 1)], unique=True, name=INDEX_NAME)
    except Exception as error:  # noqa: BLE001 - no gate means no new contact; the caller answers unavailable
        raise GateUnavailable("The contact gate's index isn't available.") from error
    _indexed.add(key)


async def touch(db, barn_id: Any, user_ids: Iterable[Any], *, session) -> List[str]:
    """Write each named person's gate in this barn, in sorted order, inside ``session``'s transaction. Returns the
    people touched. It refuses:
    * without a transaction;
    * before ``ensure_indexes`` has run in this process (it never makes the index inside a transaction);
    * ids it can't read (it never trims one)."""
    require_transaction(session)
    if getattr(db, "name", None) not in _indexed:
        raise GateUnavailable("Prepare the contact gate (ensure_indexes) before starting the transaction.")
    people = list(user_ids) if isinstance(user_ids, (list, tuple, set, frozenset)) else []
    if not _id(barn_id) or not people or not all(_id(uid) for uid in people):
        raise ValueError("A contact gate names a barn and at least one person, by their stored ids.")
    ordered = sorted(set(people))
    for uid in ordered:
        await db[COLLECTION].update_one({"barn_id": barn_id, "user_id": uid}, {"$inc": {"revision": 1}},
                                        upsert=True, session=session)
    return ordered
