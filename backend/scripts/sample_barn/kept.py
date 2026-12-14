"""The barn makers' accounts and barns: what a refresh keeps.

Each of the two barns is made by a person who signs up on the public route and creates it (``packs/people``): the
first barn's owner and the second barn's manager, the barn makers. Where the target asks for payment before access,
a barn maker's barn can be made only once the account has a plan, which a platform administrator gives it outside
the seed (a comp), between two runs. Creating the barn then moves that plan onto the barn: the plan's rows name the
barn, and the barn's row carries its tier and entitlements. So a refresh (the removal a run starts with, and the
``teardown`` command without ``--all``) keeps each barn maker's account and the barn it made, and the next run signs
the maker in and carries on in that barn; it neither signs the maker up again nor creates the barn again.

The seed records each barn maker it signs up in a row of its own (``COLLECTION``, one a slot, tagged): the account's
id, and the barn's once it is made. That record says what is kept, and nothing else does. ``keep_set`` is the whole
of the exception: the tagged rows a refresh leaves. ``teardown --all`` removes them too; the untagged rows a comp
wrote are never removed (``teardown.PLAN_COLLECTIONS``).

Plain (blocking) database calls on the seed's own collection; nothing here imports from the app.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, List, Optional

from scripts.sample_barn.tags import TAG_FILTER, tag_fields

#: The seed's own record of each barn maker: one tagged row a slot.
COLLECTION = "sample_barn_kept"
#: The two slots, in the order the barns are made.
SLOTS = ("first", "second")

#: The rows of a barn's plan that are written anew when the barn is made, inside the seed's run, so they carry the
#: tag: by the field that names the barn (measured on the app's comp and barn creation).
PLAN_ROWS = {"account_subscriptions": "account_id", "account_usage_limits": "account_id"}
#: Where the app keeps a barn maker's own membership of the barn it made.
MEMBERSHIPS = "account_memberships"
#: The app's audit trail, and the audit rows that record how a kept barn came to be: made by sign-up
#: (``routes/barn_joining``), and its plan moved onto it (``core/barn_plan.AUDIT_ACTION``). The seed's run wrote them,
#: so they carry the tag; a refresh keeps them with the barn, and the plan's own rows never say it again.
AUDIT = "audit_log"
MADE_AUDIT = ("barn.created_by_signup", "billing.barn_plan_moved")
#: How the app's own rows show a barn's creation committed (``core/barn_joining.create_own_barn``, one transaction):
#: the creator's account moved into the barn (``users.workspace`` is ``IN_A_BARN``, ``users.barn_id`` names it), and
#: the barn's row names its creator (``barns.CREATED_BY``).
IN_A_BARN = "barn"
CREATED_BY = "created_by"


@dataclass(frozen=True)
class Maker:
    """One barn maker as the seed recorded them: the slot, the account's id, and the barn's id once it is made."""
    slot: str
    user_id: str
    barn_id: Optional[str] = None


class Unverified(RuntimeError):
    """A barn maker the seed recorded without a barn, where the app's rows do not agree which barn, if any, the
    account made (``recover``). Says which slot and what disagrees, never a value. Nothing was removed or written."""

    def __init__(self, slot: str, what: str) -> None:
        self.slot = slot
        self.what = what
        super().__init__(f"the {slot} barn's maker was recorded without a barn, and {what}")

    def lines(self) -> List[str]:
        """What the script says when a refresh stops here: the stop, why, and what to do."""
        return [f"Stopped before removing anything: {self}.",
                "A run can stop after the app made a barn and before the seed recorded it. A refresh then records "
                "that barn and keeps it, but only where the maker's account and one tagged barn agree on it. Here "
                "they do not, so nothing was removed or written.",
                "Look at that account and at the barns that name it as their creator. To start again from new barn "
                "makers, run teardown --all: it removes every tagged row, those barns among them, and where payment "
                "comes before access each barn maker then needs a new plan."]


def makers(database) -> Dict[str, Maker]:
    """The barn makers the seed recorded, by slot."""
    found: Dict[str, Maker] = {}
    for row in database[COLLECTION].find(dict(TAG_FILTER), {"_id": 0}):
        slot, user_id = row.get("slot"), row.get("user_id")
        if slot in SLOTS and isinstance(user_id, str) and user_id:
            barn_id = row.get("barn_id")
            found[slot] = Maker(slot, user_id, barn_id if isinstance(barn_id, str) and barn_id else None)
    return found


def record_account(database, slot: str, user_id: str) -> None:
    """Record ``slot``'s barn maker: the account the seed just signed up."""
    _record(database, slot, {"user_id": user_id, "barn_id": None})


def record_barn(database, slot: str, barn_id: str) -> None:
    """Record the barn ``slot``'s barn maker just made."""
    _record(database, slot, {"barn_id": barn_id})


def _record(database, slot: str, fields: Dict[str, Any]) -> None:
    if slot not in SLOTS:
        raise ValueError(f"no such slot: {slot}")
    # The selector's equalities (the tag and the slot) are written into a new row; the other two fields here.
    on_insert = {field: value for field, value in tag_fields().items() if field not in TAG_FILTER}
    database[COLLECTION].update_one({**TAG_FILTER, "slot": slot}, {"$set": fields, "$setOnInsert": on_insert},
                                    upsert=True)


def keep_set(database) -> Dict[str, Dict[str, Any]]:
    """The exception to a refresh, in one place: for each collection, a selector of the tagged rows a refresh keeps.

    For each barn maker the seed recorded: the record itself, the account's row, and, once the barn is made, the
    barn's row, the maker's own membership of it, the barn's plan rows (``PLAN_ROWS``) and the audit rows of how
    the barn was made (``MADE_AUDIT``). Nothing else: every other tagged row goes, the barn makers' sessions and
    preferences and the rest of the barn's audit rows among them, and the next run makes them again."""
    found = makers(database)
    if not found:
        return {}
    keep: Dict[str, Dict[str, Any]] = {
        COLLECTION: {"slot": {"$in": sorted(found)}},
        "users": {"id": {"$in": sorted(maker.user_id for maker in found.values())}},
    }
    made = [maker for maker in found.values() if maker.barn_id]
    if made:
        barns = sorted(maker.barn_id for maker in made)
        keep["barns"] = {"id": {"$in": barns}}
        keep[MEMBERSHIPS] = {"$or": [{"barn_id": maker.barn_id, "user_id": maker.user_id}
                                     for maker in sorted(made, key=lambda entry: entry.slot)]}
        for name, field in PLAN_ROWS.items():
            keep[name] = {field: {"$in": barns}}
        keep[AUDIT] = {"barn_id": {"$in": barns}, "action": {"$in": list(MADE_AUDIT)}}
    return keep


def kept_accounts(database) -> List[str]:
    """The ids of the barn makers' accounts a refresh keeps."""
    return sorted(maker.user_id for maker in makers(database).values())


def kept_barns(database) -> List[str]:
    """The ids of the barns a refresh keeps."""
    return sorted(maker.barn_id for maker in makers(database).values() if maker.barn_id)
