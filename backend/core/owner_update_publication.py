"""FF-11-R005 (#1615; lead CQ10, #1700, 24 Nov 2026): to whom a care owner update is published.

FF11-1 (founder, 15 Nov 2026, "frozen at publish"): "The owners and lessees at the time it was sent, as training
updates work; a later owner doesn't read earlier ones." Publishing stores them on the update. The app's reads and
its email go only to those people, and only while they can still read the horse at all, as before. A row published
before the audience was recorded (no ``audience_user_ids``) keeps the rule it had.
"""
from __future__ import annotations

from typing import Any, Dict, Iterable, List, Optional

from core import leasee_grants as fd08

AUDIENCE = "audience_user_ids"


async def audience_at_publish(db, horse: Dict[str, Any]) -> List[str]:
    """The horse's owners (every owner field, a co-owner as any owner) and its lessees now, by the lease itself."""
    named = set()
    for field in fd08.OWNER_FIELDS:
        if horse.get(field):
            named.add(str(horse[field]))
    for field in fd08.OWNER_LIST_FIELDS:
        named.update(str(uid) for uid in (horse.get(field) or []) if uid)
    named.update(await fd08.active_lessee_ids(db, horse))
    return sorted(named)


def recorded(doc: Dict[str, Any]) -> Optional[List[str]]:
    """The audience stored at publish, or None for a row published before it was recorded."""
    audience = doc.get(AUDIENCE)
    return list(audience) if isinstance(audience, list) else None


def reaches(doc: Dict[str, Any], reader_ids: Iterable[str]) -> bool:
    """Whether the update was published to any of ``reader_ids``: a reader, or the minors a guardian reads for."""
    audience = recorded(doc)
    return audience is None or any(uid in audience for uid in reader_ids)
