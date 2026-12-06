"""FF-11-R005 (#1615; lead CQ10, #1700, 24 Nov 2026; the lead's ruling of 6 Dec 2026, #1700 and #1864): to whom a
care owner update is published.

FF11-1 (founder, 15 Nov 2026, "frozen at publish"): "The owners and lessees at the time it was sent, as training
updates work; a later owner doesn't read earlier ones." Publishing stores them on the update. The app's reads and
every delivery go only to those people, and only while they can still read the horse at all, as before.

An update published before the audience was recorded (no ``audience_user_ids``) reaches a reader only with reliable
evidence that they qualified when it was published (the lead, 6 Dec 2026: "If that evidence is missing, withhold the
update from an unverified reader. Do not infer the old audience from today's membership."). The evidence read:

- the update's own delivery record: the each-update email event written at publication
  (``owner_update_email.emit_care_update``) names them among its recipients;
- ownership: by the recorded changes of hands (``ownership_period.cut_for``), their present ownership began at or
  before the publication. A horse never transferred has no such date, and a horse merged from two profiles has no
  history that speaks for both, so neither proves anything;
- a lease: a lessee grant for the horse, activated at or before the publication, that had not ended, been revoked
  or been held for a new owner's review by then.

Any unreadable date or record proves nothing, so the update is withheld. One decision for every reader and delivery
path; a guardian is judged as the minors they read for.
"""
from __future__ import annotations

import logging
from datetime import datetime
from typing import Any, Dict, Iterable, List, Optional

from core import leasee_grants as fd08

logger = logging.getLogger(__name__)

AUDIENCE = "audience_user_ids"
# A lease history event after which the lessee no longer read the horse (core/leasee_grants, core/transfer_grant_review).
LEASE_ENDINGS = frozenset({"revoked", "expired", "held_for_new_owner_review"})
_LEASE_END_FIELDS = ("ends_at", "revoked_at", "held_at")

Cache = Dict[Any, Any]


async def audience_at_publish(db, horse: Dict[str, Any]) -> List[str]:
    """The horse's owners (every owner field, a co-owner as any owner), the people behind an owner record it names
    (FF-07-R001: a record is its own people) and its lessees (by the lease itself), all as they are at publication:
    someone added to the record or the lease later is never among them."""
    named = set()
    for field in fd08.OWNER_FIELDS:
        if horse.get(field):
            named.add(str(horse[field]))
    for field in fd08.OWNER_LIST_FIELDS:
        named.update(str(uid) for uid in (horse.get(field) or []) if uid)
    named.update(await fd08.people_behind(db, sorted(named)))
    named.update(await fd08.active_lessee_ids(db, horse))
    return sorted(named)


def recorded(doc: Dict[str, Any]) -> Optional[List[str]]:
    """The audience stored at publish, or None for a row published before it was recorded."""
    audience = doc.get(AUDIENCE)
    return list(audience) if isinstance(audience, list) else None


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
    try:
        published = fd08.parse_iso(doc.get("published_at"))
        proven = bool(published and doc.get("id") and doc.get("horse_id")) and (
            await _named_by_delivery_record(db, doc, uid, cache)
            or await _owner_since(db, doc, uid, published, cache)
            or await _lessee_then(db, doc, uid, published, cache))
    except Exception:  # noqa: BLE001 - fail closed: an unreadable record withholds, never shows
        logger.exception("publication evidence unreadable for owner update %s", doc.get("id"))
        proven = False
    cache[key] = proven
    return proven


async def _named_by_delivery_record(db, doc: Dict[str, Any], uid: str, cache: Cache) -> bool:
    """The update's each-update email event, written once at publication with the readers of that moment."""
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
    return isinstance(recipients, list) and uid in recipients


async def _owner_since(db, doc: Dict[str, Any], uid: str, published: datetime, cache: Cache) -> bool:
    """Their present ownership began, by the recorded changes of hands, at or before the publication."""
    from core import ownership_period   # read when used: harnesses stub core modules
    horse_key = ("merged", doc["horse_id"])
    if horse_key not in cache:
        horse = await db.horses.find_one({"id": doc["horse_id"]}, {"_id": 0, ownership_period.MERGE_FENCE: 1})
        cache[horse_key] = horse is None or bool(horse.get(ownership_period.MERGE_FENCE))
    if cache[horse_key]:
        return False   # unreadable, or merged from two profiles whose histories cannot both be spoken for
    cut = await ownership_period.cut_for(db, [uid], doc["horse_id"], cache.setdefault(("cuts",), {}))
    if not cut or cut == ownership_period.EVERY_ROW:
        return False   # not an owner now, never transferred, or no usable record: no date their ownership began
    began = fd08.parse_iso(cut)
    return began is not None and began <= published


async def _lessee_then(db, doc: Dict[str, Any], uid: str, published: datetime, cache: Cache) -> bool:
    """A lessee grant for the horse that was active at the publication."""
    key = ("leases", doc["horse_id"], uid)
    if key not in cache:
        cache[key] = await db[fd08.COLLECTION].find(
            {"horse_id": doc["horse_id"], "grant_type": fd08.GRANT_TYPE, "grantee_user_id": uid},
            {"_id": 0, "activated_at": 1, "history": 1, **{field: 1 for field in _LEASE_END_FIELDS}}).to_list(50)
    return any(_lease_active_at(grant, published) for grant in cache[key])


def _lease_active_at(grant: Dict[str, Any], at: datetime) -> bool:
    """Activated at or before ``at``; no end, revocation or hold at or before it, by the grant's fields and its
    history. A date that cannot be read proves nothing."""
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
    for entry in history:
        if not isinstance(entry, dict):
            return False
        if entry.get("event") in LEASE_ENDINGS:
            ended = fd08.parse_iso(entry.get("at"))
            if ended is None or ended <= at:
                return False
    return True
