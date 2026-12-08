"""FF-11-R005 (#1615; lead CQ10, #1700, 24 Nov 2026; the lead's ruling of 6 Dec 2026, #1700 and #1864): to whom a
care owner update is published.

FF11-1 (founder, 15 Nov 2026, "frozen at publish"): "The owners and lessees at the time it was sent, as training
updates work; a later owner doesn't read earlier ones." Publishing stores them on the update. The app's reads and
every delivery go only to those people, and only while they can still read the horse at all, as before.

An update published before the audience was recorded (no ``audience_user_ids``) reaches a reader only with reliable
evidence that they qualified when it was published (the lead, 6 Dec 2026: "If that evidence is missing, withhold the
update from an unverified reader. Do not infer the old audience from today's membership."). The evidence read:

- the update's own delivery record: the each-update email event written at publication
  (``owner_update_email.emit_care_update``) names them among its recipients. It was written just after the update was
  saved, from the owners and lessees of that later moment, so a sale or lease that landed in between could put
  someone on it who had no access at publication. It proves a reader only when nothing recorded dates their access
  after the publication: not the start of their present ownership by the recorded changes of hands, in their own
  name or through an owner record the horse names (an undated or unreadable change rules nothing out, so proves
  nothing), nor, for someone who isn't an owner now, their leases of the horse (one of them must have been active
  then);
- ownership: by the recorded changes of hands (``ownership_period.cut_for``), their present ownership began at or
  before the publication. Someone named among the owners before every recorded change who owns the horse now was an
  owner at the last change, so theirs is shown from then on, as a buyer's is from the purchase. A horse never
  transferred has no such date, and a horse merged from two profiles has no history that speaks for both, so neither
  proves anything;
- a lease: a lessee grant for the horse, issued in the update's barn (a lease reads the horse only there), activated
  at or before the publication, that had not ended or been revoked by then, nor was held for a new owner's review
  then (a hold the new owner lifted, by keeping the lease, before the publication no longer counts).

Each source is read on its own, so one that cannot be read leaves the others to decide. Any unreadable date or record
proves nothing, so with no source that proves the reader the update is withheld. One decision for every reader and
delivery path; a guardian is judged as the minors they read for.
"""
from __future__ import annotations

import logging
from datetime import datetime
from typing import Any, Dict, Iterable, List, Optional

from core import leasee_grants as fd08

logger = logging.getLogger(__name__)

AUDIENCE = "audience_user_ids"
# Lease history events (core/leasee_grants, core/transfer_grant_review): after an ending the lessee never read the
# horse again under that grant; a hold stops their reading until the new owner keeps the lease.
LEASE_ENDINGS = frozenset({"revoked", "expired"})
LEASE_HELD = "held_for_new_owner_review"
LEASE_KEPT = "kept_by_new_owner"
_LEASE_END_FIELDS = ("ends_at", "revoked_at", "held_at")

Cache = Dict[Any, Any]


async def audience_at_publish(db, horse: Dict[str, Any]) -> List[str]:
    """The horse's owners (every owner field, a co-owner as any owner), the people behind an owner record it names
    (FF-07-R001: a record is its own people) and its lessees (by the lease itself), all as they are at publication:
    someone added to the record or the lease later is never among them."""
    # Every owner field is read one way, as core/ownership_period reads it: a list names its ids, one id stored alone is
    # that owner, and anything that is not an id names nobody.
    named = {uid for field in (*fd08.OWNER_FIELDS, *fd08.OWNER_LIST_FIELDS) for value in [horse.get(field)]
             for uid in (value if isinstance(value, list) else [value]) if isinstance(uid, str) and uid}
    named.update(await fd08.people_behind(db, sorted(named)))
    named.update(await fd08.active_lessee_ids(db, horse))
    return sorted(named)


def changed_hands_after(horse: Optional[Dict[str, Any]], at: Any) -> bool:
    """Whether the horse's last recorded change of hands is dated after ``at``, an update's publication time. Its owners
    now were then not yet its owners, so the readers read now are not the update's: the publishing paths take the time
    first, read the readers after it, and refuse when this holds. A date that cannot be read shows no later change.
    This sees a change of hands written before the readers are read. One whose time is taken before the publication's
    and written after the readers are read is not seen: the update then names the seller, who no longer reads the horse,
    so no owner reads it (it fails closed). A lessee of that moment named on it still reads it while their lease still
    reads the horse."""
    stamp = fd08.parse_iso((horse or {}).get("ownership_transfer_last_at"))
    published = fd08.parse_iso(at)
    return bool(stamp and published and stamp > published)


def recorded(doc: Dict[str, Any]) -> Optional[List[str]]:
    """The audience stored at publish, or None for a row published before it was recorded."""
    audience = doc.get(AUDIENCE)
    return list(audience) if isinstance(audience, list) else None


def audience_clause(reader_ids: Iterable[str]) -> Dict[str, Any]:
    """A query clause for updates that may reach ``reader_ids``: a recorded audience naming one of them, or none recorded
    (decided by evidence). It only narrows what is read: ``reaches`` still decides every row."""
    ids = sorted({uid for uid in reader_ids if isinstance(uid, str) and uid})
    return {"$or": [{AUDIENCE: {"$in": ids}}, {AUDIENCE: None}]}


async def prime(db, docs: Iterable[Dict[str, Any]], cache: Cache) -> None:
    """Reads the delivery records of these updates' older rows in one query, into ``cache`` for ``reaches``. Only
    saves reads: if it cannot read them, each row's own lookup decides, as without it."""
    from core import owner_update_email as oue   # read when used: harnesses stub core modules
    ids = sorted({d["id"] for d in docs if isinstance(d, dict) and d.get(AUDIENCE) is None and isinstance(d.get("id"), str)
                  and d["id"] and ("delivery", d["id"]) not in cache})
    if not ids:
        return
    try:
        events = {e.get("id"): e for e in await db.task_events.find(
            {"id": {"$in": [oue.event_id(i) for i in ids]}},
            {"_id": 0, "id": 1, "barn_id": 1, "recipient_user_ids": 1, "payload_snapshot": 1}).to_list(len(ids))}
    except Exception:  # noqa: BLE001 - each row reads its own record instead
        logger.exception("delivery records unreadable for %d owner updates", len(ids))
        return
    for i in ids:
        cache[("delivery", i)] = events.get(oue.event_id(i))


async def reaches(db, doc: Dict[str, Any], reader_ids: Iterable[str], cache: Optional[Cache] = None) -> bool:
    """Whether the update was published to any of ``reader_ids``: a reader, or the minors a guardian reads for. A
    recorded audience decides by membership; an older update, by evidence that one of them qualified when it was
    published. ``cache`` (any dict, one per request) saves repeated reads across rows and readers."""
    ids = [uid for uid in reader_ids if isinstance(uid, str) and uid]
    if not ids or not doc:
        return False
    audience = recorded(doc)
    if audience is not None:
        return any(uid in audience for uid in ids)
    if doc.get(AUDIENCE) is not None:
        return False   # an audience field that is not a list: unreadable, so nobody is shown to be in it
    cache = {} if cache is None else cache
    for uid in ids:
        if await _qualified_at_publication(db, doc, uid, cache):
            return True
    return False


async def _qualified_at_publication(db, doc: Dict[str, Any], uid: str, cache: Cache) -> bool:
    key = ("qualified", doc.get("id"), uid)
    if key in cache:
        return cache[key]
    proven = False
    try:
        published = fd08.parse_iso(doc.get("published_at"))
        readable = bool(published and doc.get("id") and doc.get("horse_id") and doc.get("barn_id"))
    except Exception:  # noqa: BLE001 - fail closed: an unreadable update withholds, never shows
        logger.exception("publication time unreadable for owner update %s", doc.get("id"))
        readable = False
    if readable:
        for source in (_named_by_delivery_record, _owner_since, _lessee_then):
            try:
                if await source(db, doc, uid, published, cache):
                    proven = True
                    break
            except Exception:  # noqa: BLE001 - this source proves nothing; the others still decide
                logger.exception("publication evidence (%s) unreadable for owner update %s", source.__name__, doc.get("id"))
    cache[key] = proven
    return proven


async def _named_by_delivery_record(db, doc: Dict[str, Any], uid: str, published: datetime, cache: Cache) -> bool:
    """The update's each-update email event, written just after publication with the readers of that moment, names
    them, and nothing recorded dates their access after the publication."""
    from core import owner_update_email as oue   # read when used: harnesses stub core modules
    key = ("delivery", doc["id"])
    if key not in cache:
        cache[key] = await db.task_events.find_one(
            {"id": oue.event_id(doc["id"])}, {"_id": 0, "barn_id": 1, "recipient_user_ids": 1, "payload_snapshot": 1})
    event = cache[key]
    if not event or (event.get("payload_snapshot") or {}).get("owner_update_id") != doc["id"]:
        return False
    if event.get("barn_id") != doc.get("barn_id"):
        return False
    recipients = event.get("recipient_user_ids")
    if not (isinstance(recipients, list) and uid in recipients):
        return False
    return await _access_not_dated_after(db, doc, uid, published, cache)


async def _access_not_dated_after(db, doc: Dict[str, Any], uid: str, published: datetime, cache: Cache) -> bool:
    """Nothing recorded dates this reader's access after the publication: the start of their present ownership by the
    recorded changes of hands, in their own name or through an owner record the horse names (FF-07-R001), is at or
    before it (or there is none: never transferred, or owned throughout), and, for someone who isn't an owner now and
    holds a lease of the horse, a lease was active then."""
    from core import ownership_period   # read when used: harnesses stub core modules
    horse = await _horse(db, doc, cache)
    if horse is None:
        return False
    links = await _owner_records_of(db, horse, uid, cache)
    cut = await ownership_period.cut_for(db, [uid], doc["horse_id"], cache.setdefault(("cuts",), {}), owner_links=links)
    if cut == ownership_period.EVERY_ROW:
        return False   # an undated or unreadable change of hands rules nothing out
    if cut:
        began = fd08.parse_iso(cut)
        if began is None or began > published:
            return False   # their present ownership began after the update
    if links or _owns_now(horse, uid, ownership_period.OWNER_FIELDS):
        return True
    grants = await _leases(db, doc, uid, cache)
    return not grants or any(_lease_active_at(grant, published) for grant in grants)


async def _horse(db, doc: Dict[str, Any], cache: Cache) -> Optional[Dict[str, Any]]:
    from core import ownership_period   # read when used: harnesses stub core modules
    key = ("horse", doc["horse_id"])
    if key not in cache:
        cache[key] = await db.horses.find_one(
            {"id": doc["horse_id"]},
            {"_id": 0, ownership_period.MERGE_FENCE: 1, "ownership_transfer_last_at": 1,
             **{field: 1 for field in ownership_period.OWNER_FIELDS}})
    return cache[key]


async def _owner_records_of(db, horse: Dict[str, Any], uid: str, cache: Cache) -> List[str]:
    """The owner records the horse names on its owner fields (a list, or one id stored alone) whose own people include
    this reader now (``fd08.RECORD_PEOPLE_FIELDS``): through them the horse is theirs, so their ownership is dated by
    its changes of hands as if it were in their name."""
    from core import ownership_period   # read when used: harnesses stub core modules
    named = sorted({v for field in ownership_period.OWNER_FIELDS for value in [horse.get(field)]
                    for v in (value if isinstance(value, list) else [value]) if isinstance(v, str) and v})
    key = ("records", tuple(named), uid)
    if key not in cache:
        rows = await db.owners.find({"id": {"$in": named}, "$or": [{f: uid} for f in fd08.RECORD_PEOPLE_FIELDS]},
                                    {"_id": 0, "id": 1}).to_list(len(named)) if named else []
        cache[key] = sorted({row["id"] for row in rows if isinstance(row.get("id"), str) and row["id"]})
    return cache[key]


async def _owner_since(db, doc: Dict[str, Any], uid: str, published: datetime, cache: Cache) -> bool:
    """Their present ownership began, by the recorded changes of hands, at or before the publication."""
    from core import ownership_period   # read when used: harnesses stub core modules
    horse = await _horse(db, doc, cache)
    if horse is None or horse.get(ownership_period.MERGE_FENCE):
        return False   # unreadable, or merged from two profiles whose histories cannot both be spoken for
    cut = await ownership_period.cut_for(db, [uid], doc["horse_id"], cache.setdefault(("cuts",), {}))
    if cut == ownership_period.EVERY_ROW:
        return False   # no usable record
    if not cut:
        # Not an owner now, never transferred, or named among the owners before every recorded change. Only the last
        # is evidence: an owner now, and before the last change of hands, was one at it, so from then on.
        stamp = horse.get("ownership_transfer_last_at")
        if not stamp or not _owns_now(horse, uid, ownership_period.OWNER_FIELDS):
            return False
        cut = stamp
    began = fd08.parse_iso(cut)
    return began is not None and began <= published


def _owns_now(horse: Dict[str, Any], uid: str, fields: Iterable[str]) -> bool:
    """Named on the horse's owner fields now (a list, or one id stored alone), as core/ownership_period reads them."""
    for field in fields:
        value = horse.get(field)
        if uid in (value if isinstance(value, list) else [value]):
            return True
    return False


async def _lessee_then(db, doc: Dict[str, Any], uid: str, published: datetime, cache: Cache) -> bool:
    """A lessee grant for the horse that was active at the publication."""
    return any(_lease_active_at(grant, published) for grant in await _leases(db, doc, uid, cache))


async def _leases(db, doc: Dict[str, Any], uid: str, cache: Cache) -> List[Dict[str, Any]]:
    """All their lessee grants for the horse, issued in the update's barn (a lease reads the horse only there), however
    many ended before: the one that proves them may be any of them."""
    key = ("leases", doc["horse_id"], doc["barn_id"], uid)
    if key not in cache:
        cache[key] = await db[fd08.COLLECTION].find(
            {"horse_id": doc["horse_id"], "barn_id": doc["barn_id"], "grant_type": fd08.GRANT_TYPE, "grantee_user_id": uid},
            {"_id": 0, "activated_at": 1, "history": 1, **{field: 1 for field in _LEASE_END_FIELDS}}).to_list(None)
    return cache[key]


def _lease_active_at(grant: Dict[str, Any], at: datetime) -> bool:
    """Activated at or before ``at``; no end or revocation at or before it, and not held then, by the grant's fields
    and its history. A date that cannot be read proves nothing."""
    activated = fd08.parse_iso(grant.get("activated_at"))
    if activated is None or activated > at:
        return False
    for field in _LEASE_END_FIELDS:
        value = grant.get(field)
        if value in (None, ""):
            continue
        ended = fd08.parse_iso(value)
        if ended is None or ended <= at:
            return False
    history = grant.get("history")
    if not isinstance(history, list):
        return False
    before = []   # the endings, holds and keeps at or before ``at``, in the order the history records them
    for entry in history:
        if not isinstance(entry, dict):
            return False
        event = entry.get("event")
        if event not in LEASE_ENDINGS and event not in (LEASE_HELD, LEASE_KEPT):
            continue
        when = fd08.parse_iso(entry.get("at"))
        if when is None:
            return False
        if when <= at:
            before.append((when, event))
    held = False
    for _when, event in sorted(before, key=lambda change: change[0]):
        if event in LEASE_ENDINGS:
            return False
        held = event == LEASE_HELD
    return not held
