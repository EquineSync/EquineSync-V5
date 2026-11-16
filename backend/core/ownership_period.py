"""What a horse's new owner does not read from before their ownership began (FF-31-R009, F5a-1; lead, 16 Nov 2026).

Founder 3e-3 (15 Nov 2026): a horse's health documents, care history and released provider notes follow it to a new
owner; the previous owner's billing notes, incident notes and personal media stay with them. So an owner update of
kind ``billing`` or ``incident``, or a legacy owner media update (still in ``owner_media_updates``, or migrated into
``owner_updates`` with ``legacy_source``), written before the horse last changed hands, is not read by an owner whose
ownership began with that change. Everything else reads as before; staff reads are not filtered here at all.

The record: every owner-change path writes ``ownership_transfer_last_id`` and ``ownership_transfer_last_at`` on the
horse in the same update as its owner fields (staged acceptance, core/horse_transfer_continuity.py; single-step
acceptance, routes/horse_transfers.py; the management "completed" note, routes/horses.py). The transfer row it names
says who owned the horse before: ``from_owner_people`` on a ``horse_transfer_requests`` row (both acceptances),
``from_owner_id`` on a ``horse_transfers`` row (the management note; its people behind an owner record count too).

- A reader named among those earlier owners did not begin owning with the change, so keeps their reads.
- A horse with no stamp was never transferred: no fence.
- Fail closed: a stamp whose transfer row cannot be read, or a horse that cannot be read, fences the reader, and a
  fenced-kind row with no readable date is treated as written before the change.
"""
from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any, Dict, Iterable, List, Optional, Set

logger = logging.getLogger(__name__)

FENCED_KINDS = frozenset({"billing", "incident"})
LEGACY_MEDIA = "owner_media_updates"
# Fail closed: every dated row is before this, so a reader whose horse cannot be read sees no fenced-kind row.
EVERY_ROW = "9999-12-31T23:59:59+00:00"
_HORSE_FIELDS = ("horse_id", "horse_ids")


def fenced_kind(row: Dict[str, Any]) -> bool:
    """An owner update the previous owner keeps: billing, incident, or their media brought over from the legacy list."""
    return row.get("kind") in FENCED_KINDS or row.get("legacy_source") == LEGACY_MEDIA


def _instant(value: Any) -> Optional[datetime]:
    if not isinstance(value, str) or not value:
        return None
    try:
        out = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return out if out.tzinfo else out.replace(tzinfo=timezone.utc)


def written_before(row: Dict[str, Any], cut: Optional[str]) -> bool:
    """Whether ``row`` was written before ``cut`` (its creation, else its publication). No cut: never. A row with no
    readable date: always (fail closed)."""
    if not cut:
        return False
    limit = _instant(cut)
    written = _instant(row.get("created_at")) or _instant(row.get("published_at"))
    return limit is None or written is None or written < limit


async def _earlier_owners(db, transfer_id: Any) -> Optional[Set[str]]:
    """Who owned the horse before the transfer that stamped it, or None when its row cannot be found."""
    if not isinstance(transfer_id, str) or not transfer_id:
        return None
    accepted = await db.horse_transfer_requests.find_one({"id": transfer_id}, {"_id": 0, "from_owner_people": 1})
    if accepted is not None and isinstance(accepted.get("from_owner_people"), list):
        return {p for p in accepted["from_owner_people"] if isinstance(p, str) and p}
    note = await db.horse_transfers.find_one({"id": transfer_id}, {"_id": 0, "from_owner_id": 1})
    if note is not None and isinstance(note.get("from_owner_id"), str) and note["from_owner_id"]:
        from core.leasee_grants import people_behind
        return {note["from_owner_id"], *(await people_behind(db, [note["from_owner_id"]]))}
    return None


async def cut_for(db, reader_ids: Iterable[str], horse_id: Any,
                  cache: Optional[Dict[str, Optional[str]]] = None) -> Optional[str]:
    """The instant before which these readers (the reader, or the minor a guardian reads for) do not read the horse's
    fenced-kind rows, or None for no fence."""
    key = str(horse_id or "")
    if cache is not None and key in cache:
        return cache[key]
    readers = {r for r in reader_ids if isinstance(r, str) and r}
    try:
        horse = await db.horses.find_one({"id": key},
                                         {"_id": 0, "ownership_transfer_last_id": 1, "ownership_transfer_last_at": 1})
        if horse is None:
            cut: Optional[str] = EVERY_ROW
        elif not horse.get("ownership_transfer_last_at"):
            cut = None
        else:
            earlier = await _earlier_owners(db, horse.get("ownership_transfer_last_id"))
            cut = None if earlier is not None and readers & earlier else str(horse["ownership_transfer_last_at"])
    except Exception:  # noqa: BLE001 - fail closed (lead, 16 Nov): an unreadable record hides, never shows
        logger.exception("ownership period unreadable for horse %s", key)
        cut = EVERY_ROW
    if cache is not None:
        cache[key] = cut
    return cut


async def owner_updates_readable(db, reader_ids: Iterable[str], rows: List[Dict[str, Any]],
                                 cache: Optional[Dict[str, Optional[str]]] = None) -> List[Dict[str, Any]]:
    """``rows`` (owner updates the reader may otherwise read) without the previous owner's fenced-kind rows."""
    readers = list(reader_ids)
    cache = {} if cache is None else cache
    out = []
    for row in rows:
        if fenced_kind(row) and written_before(row, await cut_for(db, readers, row.get("horse_id"), cache)):
            continue
        out.append(row)
    return out


def _named_horses(row: Dict[str, Any]) -> List[str]:
    named: List[str] = []
    for holder in (row, row.get("data") if isinstance(row.get("data"), dict) else {}):
        for field in _HORSE_FIELDS:
            value = holder.get(field)
            for item in (value if isinstance(value, list) else [value]):
                if isinstance(item, str) and item and item not in named:
                    named.append(item)
    return named


async def legacy_media_readable(db, reader_ids: Iterable[str], rows: List[Dict[str, Any]],
                                cache: Optional[Dict[str, Optional[str]]] = None) -> List[Dict[str, Any]]:
    """Legacy owner media updates (every one is personal media) without those written before the reader's ownership
    of any horse they name began. A row naming no horse is addressed to a person, and is not fenced here."""
    readers = list(reader_ids)
    cache = {} if cache is None else cache
    out = []
    for row in rows:
        hidden = False
        for horse_id in _named_horses(row):
            if written_before(row, await cut_for(db, readers, horse_id, cache)):
                hidden = True
                break
        if not hidden:
            out.append(row)
    return out
