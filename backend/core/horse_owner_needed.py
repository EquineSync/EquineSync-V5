"""core/horse_owner_needed.py — horses that still need an owner (founder C66, option b, 3 Nov 2026).

A horse may be imported with no owner; it is then "owner needed" and stays on management's to-do until an owner is
set. Read from the records (any owner field set clears it), through the same fenced horse read every other barn
read uses, so a removed custodian never sees a horse here either.
"""
from __future__ import annotations

from typing import Any, Dict, List, Set

from core.horse_scope import horse_read_filter

# A horse no longer in the barn's care is not an owner to-do: the turnout plans' tests (archived, merged into
# another profile) plus a recorded death and an archived or inactive status. Retired horses still need an owner.
STILL_HERE_FIELDS = ("archived_at", "lifecycle_state", "life_status", "status")


def horse_still_here(horse: Dict[str, Any]) -> bool:
    return not horse.get("archived_at") and horse.get("lifecycle_state") != "merged" \
        and horse.get("life_status") != "deceased" and (horse.get("status") or "active") not in ("archived", "inactive")


def owners_named(horse: Dict[str, Any]) -> Set[str]:
    """Everyone the horse's owner fields name. Co-owners are all owners, whichever field holds them."""
    from core.leasee_grants import OWNER_FIELDS, OWNER_LIST_FIELDS
    named = [horse.get(f) for f in OWNER_FIELDS] + [i for f in OWNER_LIST_FIELDS for i in horse.get(f) or []]
    return {i for i in named if isinstance(i, str) and i}


def owners_to_copy(target: Dict[str, Any], source: Dict[str, Any]) -> Dict[str, Any]:
    """Founder C99: when only the duplicate names an owner, the kept horse takes its owner fields, co-owners and all.
    Otherwise nothing comes across: the kept horse's owners stand, and different owners are refused before this."""
    from core.leasee_grants import OWNER_FIELDS, OWNER_LIST_FIELDS
    if owners_named(target) or not owners_named(source):
        return {}
    return {f: source[f] for f in OWNER_FIELDS + OWNER_LIST_FIELDS if source.get(f)}


STAMP_FIELDS = ("ownership_transfer_last_id", "ownership_transfer_last_at")


def _stamp_moment(value: Any):
    from datetime import datetime, timezone
    try:
        moment = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    return moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)


def stamp_to_carry(target: Dict[str, Any], source: Dict[str, Any]) -> Dict[str, Any]:
    """F5a-1 (the lead, 17 Nov 2026): the merged profile's ownership stamp, when it is newer than the kept horse's.

    Rows dated before a sale must not reach the new owner through a merge, so the kept horse takes the later of the two
    stamps (core/ownership_period reads it). The kept horse's own stamp stands when it is as new or newer, or when it
    names a change with no readable date (already fenced: fail closed). A merged profile with no stamp carries nothing.
    The cost, fail closed: fenced-kind rows on the kept profile from before the merged profile's sale are fenced too."""
    if not _stamped(source):
        return {}
    carry = {f: source.get(f) for f in STAMP_FIELDS}   # both, together: never a new date beside an old id
    if not _stamped(target):
        return carry
    merged_at = _stamp_moment(source.get("ownership_transfer_last_at"))
    if merged_at is None:
        return carry   # it names a change with no readable date: fenced from every row today, so it carries (fail closed)
    kept_at = _stamp_moment(target.get("ownership_transfer_last_at"))
    if kept_at is None or merged_at <= kept_at:
        return {}      # the kept horse's own is as new or newer, or undated (already fenced from every row)
    return carry


def _stamped(horse: Dict[str, Any]) -> bool:
    return bool(horse.get("ownership_transfer_last_id") or horse.get("ownership_transfer_last_at"))


def merge_fence_marker(target: Dict[str, Any], source: Dict[str, Any]) -> Dict[str, Any]:
    """The lead's review of #1567: when both profiles name different changes of hands, the kept horse's history (its
    own transfer rows) says nothing about the merged profile's, so an owner continuing through one change could read
    the other profile's earlier owner's rows. The kept horse then grants no continuing-owner exemption: its fence is
    the stamp (core/ownership_period.cut_for reads this). Over-fences, never under-fences."""
    from core.ownership_period import MERGE_FENCE
    if source.get(MERGE_FENCE):   # a profile itself made by such a merge passes it on (chained merges)
        return {MERGE_FENCE: True}
    if _stamped(target) and _stamped(source) and \
            target.get("ownership_transfer_last_id") != source.get("ownership_transfer_last_id"):
        return {MERGE_FENCE: True}
    return {}


async def _owner_people(db, horse: Dict[str, Any]) -> Set[str]:
    """Who the owner fields mean: an owner record counts as the people linked to it, so one person entered once as a record
    and once by their account is one owner. A record with nobody linked yet stands for itself."""
    named = owners_named(horse)
    people = set(named)
    fields = ("user_id", "owner_user_id", "account_user_id", "linked_user_id", "user_ids")
    for record in await db.owners.find({"id": {"$in": sorted(named)}}, {"_id": 0, "id": 1, **{f: 1 for f in fields}}).to_list(50):
        linked = {v for v in (*[record.get(f) for f in fields[:-1]], *(record.get("user_ids") or [])) if isinstance(v, str) and v}
        if linked:
            people.discard(record.get("id"))
            people |= linked
    return people


async def a_minor_would_come_across(db, target: Dict[str, Any], source: Dict[str, Any]) -> bool:
    """Founder C104: a horse reaches a minor only through a guardian's act, and a merge isn't one."""
    from core.leasee_grants import known_minor
    if not owners_to_copy(target, source):
        return False
    return any([await known_minor(db, uid, source.get("barn_id") or "") for uid in sorted(await _owner_people(db, source))])


async def owners_differ(db, first: Dict[str, Any], second: Dict[str, Any]) -> bool:
    """Founder C91: two profiles naming different owners aren't merged until ownership is determined. A profile with no
    owner isn't a dispute."""
    one, other = await _owner_people(db, first), await _owner_people(db, second)
    return bool(one) and bool(other) and one != other


async def owner_needed(db, user: Dict[str, Any]) -> List[Dict[str, Any]]:
    from core.leasee_grants import OWNER_FIELDS, OWNER_LIST_FIELDS
    projection = {"_id": 0, "id": 1, "name": 1, **{f: 1 for f in STILL_HERE_FIELDS},
                  **{f: 1 for f in OWNER_FIELDS + OWNER_LIST_FIELDS}}
    rows = await db.horses.find(horse_read_filter(user), projection).to_list(2000)
    found = [{"horse_id": h.get("id"), "name": h.get("name"), "reason": "No owner is set for this horse."}
             for h in rows if h.get("id") and horse_still_here(h)
             and not any(h.get(f) for f in OWNER_FIELDS) and not any(h.get(f) for f in OWNER_LIST_FIELDS)]
    return sorted(found, key=lambda h: str(h.get("name") or "").lower())
