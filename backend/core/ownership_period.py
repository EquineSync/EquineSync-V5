"""What a horse's new owner does not read from before their ownership began (FF-31-R009, F5a-1; lead, 16 Nov 2026).

Founder 3e-3 (15 Nov 2026): a horse's health documents, care history and released provider notes follow it to a new
owner; the previous owner's billing notes, incident notes and personal media stay with them. So an owner update of
kind ``billing`` or ``incident``, or a legacy owner media update (still in ``owner_media_updates``, or migrated into
``owner_updates`` with ``legacy_source``), written before the horse last changed hands, is not read by an owner whose
ownership began with that change. Everything else reads as before; staff reads are not filtered here at all.

The record: every owner-change path writes ``ownership_transfer_last_id`` and ``ownership_transfer_last_at`` on the
horse in the same update as its owner fields (staged acceptance, core/horse_transfer_continuity.py; single-step
acceptance, routes/horse_transfers.py; the management "completed" note, routes/horses.py). The transfer row it names
says who owned the horse before: ``from_owner_people`` (and ``from_owner_user_id``) on a ``horse_transfer_requests``
row (both acceptances); a ``horse_transfers`` row (the management note) carries only ``from_owner_id`` today, so it
names nobody who continued (HLC is adding ``from_owner_people`` there; this reads it when present).

- A reader named among those earlier owners did not begin owning with the change, so keeps their reads.
- A horse with no stamp was never transferred: no fence.
- Fail closed: a stamp whose transfer row cannot be read, or a horse that cannot be read, fences the reader, and a
  fenced-kind row with no readable date is treated as written before the change.
"""
from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any, Dict, FrozenSet, Iterable, List, Optional, Set, Tuple

logger = logging.getLogger(__name__)

FENCED_KINDS = frozenset({"billing", "incident"})
# Set on a kept horse by a merge of two profiles that each named a different change of hands (core/horse_owner_needed
# .merge_fence_marker): the kept horse's history can't speak for the merged profile's, so nobody is exempt, and the
# fence is the stamp (the lead's review of #1567, 17 Nov 2026).
MERGE_FENCE = "ownership_fence_from_merge"
LEGACY_MEDIA = "owner_media_updates"
# Fail closed: every dated row is before this, so a reader whose horse cannot be read sees no fenced-kind row.
EVERY_ROW = "9999-12-31T23:59:59+00:00"
_HORSE_FIELDS = ("horse_id", "horse_ids")


def fenced_kind(row: Dict[str, Any]) -> bool:
    """An owner update the previous owner keeps: billing, incident, or their media brought over from the legacy list."""
    return row.get("kind") in FENCED_KINDS or row.get("legacy_source") == LEGACY_MEDIA


def _instant(value: Any) -> Optional[datetime]:
    """An ISO string (a trailing Z or none) or a datetime, as an aware instant; a naive one is read as UTC."""
    if isinstance(value, datetime):
        out = value
    elif isinstance(value, str) and value:
        try:
            out = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
    else:
        return None
    return out if out.tzinfo else out.replace(tzinfo=timezone.utc)


def _written(row: Dict[str, Any]) -> Optional[datetime]:
    """When a row was written: a migrated legacy media row by the legacy row's own date, kept as
    ``legacy_created_at`` (None when it had none: undated); otherwise its creation, and only with no creation date at
    all its publication. A creation date that is there but unreadable is undated (lead, 17 Nov: rule 2)."""
    if row.get("legacy_source") == LEGACY_MEDIA and "legacy_created_at" in row:
        return _instant(row.get("legacy_created_at"))
    if row.get("created_at") not in (None, ""):
        return _instant(row.get("created_at"))
    return _instant(row.get("published_at"))


def written_before(row: Dict[str, Any], cut: Optional[str]) -> bool:
    """Whether ``row`` was written before ``cut``. No cut: never. A row with no readable date: always (fail closed)."""
    if not cut:
        return False
    limit = _instant(cut)
    written = _written(row)
    return limit is None or written is None or written < limit


TRANSFER_COLLECTIONS = ("horse_transfer_requests", "horse_transfers")
# Every completed change of hands on a horse is read from these: an accepted transfer request
# (staged or single-step acceptance) and a completed management note, each with the field that dates it.
HISTORY = (("horse_transfer_requests", "accepted", "accepted_at"), ("horse_transfers", "completed", "created_at"))
# The walk is bounded (lead, 17 Nov 01:18Z): a horse with more recorded changes than this is not read on, and the
# fence stays at the last change.
HISTORY_CAP = 200


def _before_list(row: Dict[str, Any]) -> Optional[Set[str]]:
    """The owners before this change as recorded on its row (from_owner_people, from_owner_user_id), or None."""
    people = row.get("from_owner_people")
    starter = row.get("from_owner_user_id")
    if not isinstance(people, list) and not (isinstance(starter, str) and starter):
        return None   # no list recorded at the transfer: nobody is shown to have continued
    earlier = {p for p in (people if isinstance(people, list) else []) if isinstance(p, str) and p}
    if isinstance(starter, str) and starter:
        earlier.add(starter)
    return earlier


async def _earlier_owners(db, transfer_id: Any) -> Optional[Set[str]]:
    """The people the transfer that stamped the horse records as its owners before it (``from_owner_people``, and
    ``from_owner_user_id`` where the row has one), or None when there is no such list. Every transfer ends with a sole
    new owner, so this list is what tells a new owner who already owned the horse (a co-owner buying the other out)
    from a buyer (lead with HLC, 16 Nov). A management "completed" row with only ``from_owner_id`` has no list, so it
    proves nobody continued: fail closed (HLC is adding ``from_owner_people`` to that path)."""
    if not isinstance(transfer_id, str) or not transfer_id:
        return None
    for collection in TRANSFER_COLLECTIONS:
        row = await db[collection].find_one({"id": transfer_id},
                                            {"_id": 0, "from_owner_people": 1, "from_owner_user_id": 1})
        if row is None:
            continue
        return _before_list(row)
    return None


async def _history(db, horse_id: str, stamp: str, stamp_id: Any) -> Optional[List[Tuple[datetime, Optional[Set[str]]]]]:
    """The horse's recorded changes of hands up to the last one, newest first, each with its recorded before-list;
    or None when the history cannot be used, which fails closed to the last change:
    - the last change's date is unreadable;
    - a row for the horse has no status the walk can classify (an older row could be a sale it would miss), or a
      finished change (accepted / completed) is undated;
    - the stamped change itself (``ownership_transfer_last_id``) is not among the finished changes read: moved off
      the horse by a merge, or unreadable (lead, 17 Nov: an empty history must never read as "on every list");
    - more than HISTORY_CAP rows, or the read fails."""
    try:
        limit = _instant(stamp)
        if limit is None:
            return None
        changes, read, stamped = [], 0, False
        for collection, status, at_field in HISTORY:
            fields = {"_id": 0, "id": 1, "status": 1, at_field: 1, "from_owner_people": 1, "from_owner_user_id": 1}
            rows = await db[collection].find({"horse_id": horse_id}, fields).to_list(HISTORY_CAP + 1)
            read += len(rows)
            if read > HISTORY_CAP:
                return None
            for row in rows:
                if not isinstance(row.get("status"), str) or not row["status"]:
                    return None
                if row["status"] != status:
                    continue   # pending, approved, declined, cancelled: not a change of hands
                at = _instant(row.get(at_field))
                if at is None:
                    return None
                stamped = stamped or (isinstance(stamp_id, str) and row.get("id") == stamp_id)
                if at <= limit:
                    changes.append((at, _before_list(row)))
        if not stamped:
            return None
        return sorted(changes, key=lambda change: change[0], reverse=True)
    except Exception:  # noqa: BLE001 - fail closed to the last change of hands
        logger.exception("transfer history unreadable for horse %s", horse_id)
        return None


def _ownership_began(history: List[Tuple[datetime, Optional[Set[str]]]], who: str) -> Optional[str]:
    """For one identity: the newest recorded change whose list does not name them, which is where their ownership
    began, or None when every recorded list names them. Each identity walks alone, so one cannot carry another past
    a change it was no part of (CodeRabbit on #1551)."""
    for at, before in history:
        if before is not None and who in before:
            continue   # an owner before this change too
        return at.isoformat()
    return None


OWNER_FIELDS = ("owner_id", "primary_owner_id", "secondary_owner_ids", "owner_user_id", "owner_user_ids")
Cache = Dict[Tuple[str, FrozenSet[str], FrozenSet[str], FrozenSet[str]], Optional[str]]


def _owners_now(horse: Dict[str, Any]) -> Set[str]:
    out: Set[str] = set()
    for field in OWNER_FIELDS:
        value = horse.get(field)
        out.update(v for v in (value if isinstance(value, list) else [value]) if isinstance(v, str) and v)
    return out


async def _owning_now(db, horse: Dict[str, Any], owners: Set[str], people: FrozenSet[str]) -> FrozenSet[str]:
    """Which of ``people`` own the horse now: named on its owner fields, or linked now to an owner record named there,
    as the readers of an owner update read a record (core/leasee_grants.people_named_here: a record of the horse's own
    barn, by ``RECORD_PEOPLE_FIELDS``; a record of another barn, or a horse of none, names no one). Saying who owns now
    is all a link does here: it never exempts anyone (``cut_for``)."""
    from core.leasee_grants import RECORD_PEOPLE_FIELDS
    direct = people & owners
    rest = sorted(people - direct)
    barn_id = horse.get("barn_id")
    if not rest or not owners or not isinstance(barn_id, str) or not barn_id:
        return frozenset(direct)
    linked: Set[str] = set()
    records = await db.owners.find(
        {"id": {"$in": sorted(owners)}, "barn_id": barn_id, "$or": [{f: {"$in": rest}} for f in RECORD_PEOPLE_FIELDS]},
        {"_id": 0, **{f: 1 for f in RECORD_PEOPLE_FIELDS}}).to_list(None)
    for record in records:
        for field in RECORD_PEOPLE_FIELDS:
            value = record.get(field)
            linked.update(v for v in (value if isinstance(value, list) else [value]) if v in rest)
    return frozenset(direct | linked)


async def cut_for(db, reader_ids: Iterable[str], horse_id: Any, cache: Optional[Cache] = None, *,
                  owner_links: Iterable[str] = (), wards: Iterable[str] = ()) -> Optional[str]:
    """The instant before which these readers (people: a reader, or the minors a guardian reads for) do not read the
    horse's fenced-kind rows, or None for no fence.
    - Only an owner is fenced: a reader who owns the horse now neither directly (named on its owner fields) nor through
      an owner record (``_owning_now``) reads as before (a lessee, FD-08). The record link is resolved here, where the
      fence is decided, for each person judged, so no caller can leave it out (#1888, the lead's ruling on 4015cd75,
      item 1). ``owner_links`` (owner records a caller found linked to the reader now) count as well, towards that and
      towards nothing else.
    - A reader who owns the horse now is judged as themselves. Otherwise ``wards`` (the minors a verified guardian
      reads for) who own it now, directly or through an owner record, are judged in their place; the ward list is
      candidates, so only owning wards count.
    - Exemption is plain membership of ``reader_ids`` in the list recorded on the transfer row, never through a
      link: who stands behind a record now is not who owned the horse at the sale (lead, 16 Nov 22:03Z)."""
    given = list(reader_ids)
    if not given or any(not isinstance(r, str) or not r for r in given):
        return EVERY_ROW   # a reader with no usable id is never taken for a non-owner (lead, 17 Nov)
    readers = frozenset(given)
    links = frozenset(r for r in owner_links if isinstance(r, str) and r)
    minors = frozenset(r for r in wards if isinstance(r, str) and r)
    key = (str(horse_id or ""), readers, links, minors)
    if cache is not None and key in cache:
        return cache[key]
    try:
        horse = await db.horses.find_one({"id": key[0]}, {"_id": 0, "barn_id": 1, "ownership_transfer_last_id": 1,
                                                          MERGE_FENCE: 1, "ownership_transfer_last_at": 1,
                                                          **{f: 1 for f in OWNER_FIELDS}})
        if horse is None:
            cut: Optional[str] = EVERY_ROW
        else:
            owners = _owners_now(horse)
            stamp = horse.get("ownership_transfer_last_at")
            # Never transferred (no change named or dated): nobody is fenced, so no owner record is read for it (the
            # fresh review of ed8b7a82: one that could not be read would otherwise hide a horse never sold).
            never_sold = not stamp and not horse.get("ownership_transfer_last_id")
            owning = frozenset() if never_sold else await _owning_now(db, horse, owners, readers | minors)
            judged = readers if readers & owning or links & owners else minors & owning
            if never_sold:
                cut = None
            elif not judged and not minors:
                cut = None   # not an owner now (a lessee, FD-08)
            elif not stamp:
                cut = EVERY_ROW   # a change of hands named but undated: fail closed
            elif horse.get(MERGE_FENCE):
                cut = str(stamp)   # merged from two profiles with different changes: nobody is exempt
            else:
                # A horse reached only as a guardian, with no ward owning it now (directly or through an owner
                # record): nobody is judged, so nobody is shown to have continued and the fence stays at the last
                # change. A ward who owns it is judged as themselves, and continues only by plain membership.
                earlier = await _earlier_owners(db, horse.get("ownership_transfer_last_id"))
                continuing = sorted(judged & earlier) if earlier is not None else []
                history = await _history(db, key[0], str(stamp), horse.get("ownership_transfer_last_id")) if continuing else None
                if history is None:
                    cut = str(stamp)   # nobody continued through the last change, or the history cannot be used
                else:
                    # Judged as any of these identities (a guardian's wards), the reader reads what at least one of
                    # them may read on their own: the earliest start among them, or none if one owned it throughout.
                    starts = [_ownership_began(history, who) for who in continuing]
                    cut = None if None in starts else min(starts, key=lambda at: _instant(at))
    except Exception:  # noqa: BLE001 - fail closed (lead, 16 Nov): an unreadable record hides, never shows
        logger.exception("ownership period unreadable for horse %s", key[0])
        cut = EVERY_ROW
    if cache is not None:
        cache[key] = cut
    return cut


async def owner_updates_readable(db, rows: List[Dict[str, Any]], *, reader_ids: Iterable[str],
                                 guarded: Optional[Dict[str, List[Tuple[str, str]]]] = None,
                                 cache: Optional[Cache] = None, owner_links: Iterable[str] = ()) -> List[Dict[str, Any]]:
    """``rows`` (owner updates this reader may otherwise read) without the previous owner's fenced-kind rows. A row
    on a horse in ``guarded`` (C47 row 13: horse id -> [(minor id, first name)]) is a guardian's copy, judged as the
    minors it is for, never as the guardian. ``owner_links``: the owner records linked to the reader now (#1888,
    r4866141555): as for legacy media, they make the reader an owner now, judged as one, and exempt no one."""
    readers, links = list(reader_ids), list(owner_links)
    cache = {} if cache is None else cache
    out = []
    for row in rows:
        hid = row.get("horse_id")
        ward_copy = bool(guarded and hid in guarded)
        who = [uid for uid, _name in guarded[hid]] if ward_copy else readers
        if fenced_kind(row) and written_before(row, await cut_for(db, who, hid, cache,
                                                                   owner_links=() if ward_copy else links)):
            continue
        out.append(row)
    return out


async def owner_update_readable(db, row: Dict[str, Any], *, reader_ids: Iterable[str],
                                guarded: Optional[Dict[str, List[Tuple[str, str]]]] = None,
                                cache: Optional[Cache] = None, owner_links: Iterable[str] = ()) -> bool:
    return bool(await owner_updates_readable(db, [row], reader_ids=reader_ids, guarded=guarded, cache=cache,
                                             owner_links=owner_links))


def _named_horses(row: Dict[str, Any]) -> List[str]:
    named: List[str] = []
    for holder in (row, row.get("data") if isinstance(row.get("data"), dict) else {}):
        for field in _HORSE_FIELDS:
            value = holder.get(field)
            for item in (value if isinstance(value, list) else [value]):
                if isinstance(item, str) and item and item not in named:
                    named.append(item)
    return named


async def legacy_media_readable(db, rows: List[Dict[str, Any]], *, reader_ids: Iterable[str],
                                owner_links: Iterable[str] = (), guarded_horses: Iterable[str] = (),
                                wards: Iterable[str] = (), cache: Optional[Cache] = None) -> List[Dict[str, Any]]:
    """Legacy owner media updates (each one personal media) without those written before the reader's ownership of
    any horse they name began. A row naming no horse is addressed to a person, and is not fenced here.
    ``owner_links``: the reader's owner records (they say who owns now, never exempt). ``guarded_horses``: horses the
    reader reaches only as a verified guardian, judged as their ``wards`` (care_item_instructions.guardian_horse_ids)."""
    readers, links, guarded, minors = list(reader_ids), list(owner_links), set(guarded_horses), list(wards)
    cache = {} if cache is None else cache
    out = []
    for row in rows:
        hidden = False
        for horse_id in _named_horses(row):
            cut = await cut_for(db, readers, horse_id, cache, owner_links=links,
                                wards=minors if horse_id in guarded else ())
            if written_before(row, cut):
                hidden = True
                break
        if not hidden:
            out.append(row)
    return out
