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
    """Make the unique (barn, person) index. Call it before starting the transaction that touches gates: a collection
    made concurrently outside an open transaction fails that transaction at commit. Without the index, two
    transactions could each insert a first gate for the same person, and neither would conflict with the other.
    Nothing is remembered (review 2), so a collection dropped since is made again here, with its index."""
    try:
        await db[COLLECTION].create_index([("barn_id", 1), ("user_id", 1)], unique=True, name=INDEX_NAME)
    except Exception as error:  # noqa: BLE001 - no gate means no new contact; the caller answers unavailable
        raise GateUnavailable("The contact gate's index isn't available.") from error


async def has_unique_index(collection, name: str) -> bool:
    """Whether ``collection`` has the unique index ``name`` now. Read outside any transaction (indexes can't be
    listed inside one); a collection that doesn't exist, or a store that can't answer, has none."""
    try:
        spec = (await collection.index_information()).get(name)
    except Exception:  # noqa: BLE001 - no answer means no index, and the caller refuses
        return False
    return bool(spec and spec.get("unique"))


async def touch(db, barn_id: Any, user_ids: Iterable[Any], *, session) -> List[str]:
    """Write each named person's gate in this barn, in sorted order, inside ``session``'s transaction. Returns the
    people touched. It refuses:
    * without a transaction;
    * when the gate's unique index isn't there (it never makes it inside a transaction: ``ensure_indexes`` first);
    * ids it can't read (it never trims one)."""
    require_transaction(session)
    people = list(user_ids) if isinstance(user_ids, (list, tuple, set, frozenset)) else []
    if not _id(barn_id) or not people or not all(_id(uid) for uid in people):
        raise ValueError("A contact gate names a barn and at least one person, by their stored ids.")
    ordered = sorted(set(people))
    # Read through the session first, so the transaction holds the collection before the index is checked. A drop that
    # comes after the check then waits for this transaction, which writes while the unique index is still there; the
    # drop runs after the commit. Without the read the drop finished first and the transaction made the collection
    # again without its unique index (reviews 3 and 4).
    await db[COLLECTION].find_one({"barn_id": barn_id, "user_id": ordered[0]}, {"_id": 1}, session=session)
    if not await has_unique_index(db[COLLECTION], INDEX_NAME):
        raise GateUnavailable("Prepare the contact gate (ensure_indexes) before starting the transaction.")
    for uid in ordered:
        await db[COLLECTION].update_one({"barn_id": barn_id, "user_id": uid}, {"$inc": {"revision": 1}},
                                        upsert=True, session=session)
    return ordered
