"""Email cadence for routine published owner updates (FF-29-R009, founder
answer QR-029, 2 Oct 2026). Dormant: nothing changes unless ``COMMS_FEATURES``
names ``owner_update_email`` (it also needs ``dispatch_ledger``).

QR-029: routine published care and training owner updates are in the app at
once for their authorized recipients. Routine email defaults to one daily
digest; an owner may choose an email for each update, or none. Quiet hours
apply. Invoices, direct messages, urgent alerts and mandatory notices keep
their own rules and are never affected by this setting.

This module covers the preference and "each update": publishing a care
update emits one dispatcher event addressed to exactly the people who can
read that update in the app (never more), and the dispatcher emails a
recipient only when their cadence is "each" now and has been since before
the update was published, so switching to "each" never replays earlier
updates. "Daily" (the default) is served by the owner daily digest's
"Owner updates" section (``digest_updates``, part b); "off" sends neither.
The daily cutoff is the digest's existing hour (founder pending: QR-029
leaves the exact cutoff and time zone open).

Each update lands in at most one email: the dispatcher notes on the event
whom it will email one by one (``EACH_EMAILED``), and the digest leaves out
whoever is noted. While the event is not yet dispatched (held for quiet hours
or deferred), a noted reader who has since chosen "daily" and has no email
taken in the delivery ledger is claimed by the digest (moved to
``DIGEST_CLAIMED`` in one write); the dispatcher does not email a reader
claimed before it notes them. A later pass that no longer emails a noted
reader takes the note back only when the ledger shows no email taken for
them. For a minor whose own email is held (their guardians receive it), an
email taken for one of their guardians counts as theirs, so a guardian who
already has it is not sent it again (a 13 to 17 minor's own deferred email is
not held: the digest still copies their guardians, as it does every day). Where a reader switches to "daily" in the moment between the
dispatcher noting them and the send, both emails can go (milliseconds).

The choice at sending decides among updates published under a choice that
sends: an update published while "daily" and switched to "each" before the
digest still lands in the digest; one published while "each" and switched
to "daily" before it was emailed lands in the digest instead; "off" at
digest time sends nothing pending. An update published while "off" is never
sent later, and neither is one older than the recorded history of choices
(``HISTORY``: no replay when the moment cannot be shown).
"""
from __future__ import annotations

import hashlib
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from core import comms_features

FEATURE = "owner_update_email"
EVENT_TYPE = "owner_update.published"
CATEGORY = "owner_update"
DAILY, EACH, OFF = "daily", "each", "off"
CADENCES = (DAILY, EACH, OFF)
DEFAULT = DAILY
# Lessees join through their lease (FF-07-R004), not the horse's lessee_user_ids,
# which keeps an expired lease until the expiry pass runs.
OWNER_FIELDS = ("owner_id", "primary_owner_id", "secondary_owner_ids", "owner_user_id", "owner_user_ids")
# QR-029 governs routine updates only. Incident and billing updates, and any
# update sensitive enough to need review, keep their own rules (none of them
# is emailed by this module).
ROUTINE_KINDS = frozenset({"routine", "training", "wellness", "recap"})
# Its own template name (notifications._dispatch_event passes it for this
# event type): not on the founder's guardian-copy notice allowlist
# (minor_communication.NOTICE_TEMPLATE_ALLOWLIST), so the minor rules apply
# in full: a 13 to 17 owner's guardians are copied, an under-13's receive it.
EMAIL_TEMPLATE = "owner_update_notice"
# Kept apart from the task engine's tenant so the staff horse timeline and
# staff activity (which read the default tenant) do not list these events.
TENANT = "owner_update_email"
# Part (b): the owner daily digest carries the "Owner updates" section.
DAILY_DIGEST_AVAILABLE = True
# On the dispatcher event: the readers the dispatcher will email one by one,
# and the readers the daily digest took over while the event was held.
EACH_EMAILED = "each_email_user_ids"
DIGEST_CLAIMED = "digest_user_ids"
# notifications.DELIVERY_COLLECTION and the states in which an email was taken
# (named here to avoid importing notifications).
DELIVERY_LEDGER = "notification_deliveries"
EMAIL_TAKEN = ("accepted", "sending", "outcome_unknown")
DIGEST_LOOKBACK_DAYS = 7
# Earlier choices, oldest first: {"cadence", "since"} (since None = always).
HISTORY = "owner_update_email_history"
HISTORY_KEPT = 20


def enabled() -> bool:
    return comms_features.enabled(FEATURE) and comms_features.enabled("dispatch_ledger")


def choice(prefs: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    value = (prefs or {}).get("owner_update_email")
    if value not in CADENCES:
        return {"cadence": DEFAULT, "changed_at": None}
    return {"cadence": value, "changed_at": (prefs or {}).get("owner_update_email_changed_at")}


def _instant(value) -> Optional[datetime]:
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def cadence_at(prefs: Optional[Dict[str, Any]], when) -> Optional[str]:
    """The cadence in force at ``when``: the current choice since it was made,
    else the latest earlier choice made at or before ``when``, the default
    when no change was ever recorded; None when the moment is older than the
    recorded history (cannot be shown)."""
    current = choice(prefs)
    moment = _instant(when)
    if moment is None:
        return None
    changed = _instant(current["changed_at"])
    if current["changed_at"] is None or (changed is not None and changed <= moment):
        return current["cadence"]
    history = (prefs or {}).get(HISTORY) or []
    if not history:
        return DEFAULT  # only stamped, never changed: the default applied before
    for entry in reversed(history):
        since = (entry or {}).get("since")
        since_at = _instant(since) if since is not None else None
        if since is None or (since_at is not None and since_at <= moment):
            return entry.get("cadence") if entry.get("cadence") in CADENCES else None
    return None


def wants_each_email(prefs: Optional[Dict[str, Any]], event: Dict[str, Any]) -> bool:
    """An email for this one update: cadence "each" now, chosen at or before
    the update was published (no replay of what came before the switch)."""
    current = choice(prefs)
    if current["cadence"] != EACH:
        return False
    changed, published = _instant(current["changed_at"]), _instant(event.get("occurred_at"))
    if changed is None or published is None:
        return False  # without both moments, no replay cannot be shown
    return changed <= published


def is_routine(doc: Dict[str, Any]) -> bool:
    return doc.get("kind", "routine") in ROUTINE_KINDS and not doc.get("sensitive")


def _ids(values) -> List[str]:
    out: List[str] = []
    for value in values if isinstance(values, (list, tuple)) else [values]:
        if value and str(value) not in out:
            out.append(str(value))
    return out


async def care_update_audience(db, doc: Dict[str, Any]) -> List[str]:
    """Who reads this update in the app today (routes/owner_updates.py): a
    horse_owner of the update's barn named on the horse, for a published,
    owner-facing update. Current principals only."""
    if (doc.get("status") != "published" or doc.get("visibility") != "owner_facing"
            or doc.get("archived_at") or not is_routine(doc)):
        return []
    horse = await db.horses.find_one({"id": doc.get("horse_id"), "barn_id": doc.get("barn_id")}, {"_id": 0})
    if not horse:
        return []
    named: List[str] = []
    for field in OWNER_FIELDS:
        for uid in _ids(horse.get(field)):
            if uid not in named:
                named.append(uid)
    from core import leasee_grants as fd08
    for uid in await fd08.active_lessee_ids(db, horse):
        if uid not in named:
            named.append(uid)
    if not named:
        return []
    from core.account_memberships import PRINCIPAL_STATUS_PROJECTION, principal_is_current
    barn = doc.get("barn_id") or "primary"
    # A horse owner of this barn: by home barn (a legacy user with none reads
    # the primary barn) or by an active owner membership there, under the same
    # rule the app uses to offer a second barn (core/active_barn._other_memberships).
    rows = await db.account_memberships.find(
        {"user_id": {"$in": named}, "membership_status": "active", "account_type": "facility", "role": "horse_owner"},
        {"_id": 0, "user_id": 1, "barn_id": 1, "account_id": 1, "source": 1}).to_list(len(named) * 10)
    members = {m["user_id"] for m in rows
               if (m.get("barn_id") or m.get("account_id")) == barn and m.get("source") != "users_mirror"}
    users = await db.users.find({"id": {"$in": named}},
                                {**PRINCIPAL_STATUS_PROJECTION, "role": 1, "barn_id": 1}).to_list(len(named))
    readers = [u for u in users if principal_is_current(u) and (
        u["id"] in members or (u.get("role") == "horse_owner" and (u.get("barn_id") or "primary") == barn))]
    return sorted(u["id"] for u in readers)


async def current_audience(db, event: Dict[str, Any]) -> List[str]:
    """Who may still read the update when its email goes out: an update
    archived, or a horse whose owners changed, since publishing reaches
    no one it no longer reaches in the app."""
    update_id = (event.get("payload_snapshot") or {}).get("owner_update_id")
    doc = await db.owner_updates.find_one({"id": update_id, "barn_id": event.get("barn_id")}, {"_id": 0}) if update_id else None
    return await care_update_audience(db, doc) if doc else []


async def each_email_taken(db, event_id: str, user_id: str, barn_id: Optional[str]) -> bool:
    """Whether the ledger shows this reader's email of the update as taken.
    When the reader's own email is held (notifications.EMAIL_HELD; for a minor
    their guardians receive it, and the ledger keys those rows by guardian),
    an email taken for one of their current guardians counts as theirs; another
    reader's email never does."""
    own = await db[DELIVERY_LEDGER].find_one(
        {"event_id": event_id, "user_id": user_id, "channel": "email"}, {"_id": 0, "state": 1})
    if (own or {}).get("state") in EMAIL_TAKEN:
        return True
    if (own or {}).get("state") != "held":
        return False
    from core import minor_communication as mc
    guardians = sorted({g for item in await mc.resolve_minor_recipients(db, barn_id=barn_id or "primary", user_ids=[user_id])
                        for g in item.get("guardian_user_ids") or []})
    return bool(guardians) and bool(await db[DELIVERY_LEDGER].find_one(
        {"event_id": event_id, "user_id": {"$in": guardians}, "channel": "email", "state": {"$in": list(EMAIL_TAKEN)}},
        {"_id": 1}))


async def digest_updates(db, user_id: str, prefs: Optional[Dict[str, Any]], since, until) -> List[Dict[str, Any]]:
    """The care updates for this reader's daily digest, published in
    (since, until]: still readable by them now, published while their cadence
    was "daily" (or "each" and switched to "daily" before it was emailed),
    and not emailed one by one. Nothing while "off". Read when the digest is
    built (previews too), which also claims held updates for the digest."""
    current = choice(prefs)
    if current["cadence"] == OFF:
        return []
    named = {"$or": [{field: user_id} for field in OWNER_FIELDS]}
    horses = await db.horses.find(named, {"_id": 0, "id": 1}).to_list(200)
    leased = await db.horse_access_grants.find(
        {"grantee_user_id": user_id, "grant_type": "lessee", "status": "active"}, {"_id": 0, "horse_id": 1}).to_list(200)
    horse_ids = sorted({h["id"] for h in horses} | {g["horse_id"] for g in leased if g.get("horse_id")})
    if not horse_ids:
        return []
    docs = await db.owner_updates.find(
        {"horse_id": {"$in": horse_ids}, "status": "published", "visibility": "owner_facing",
         "published_at": {"$gt": since, "$lte": until}}, {"_id": 0}).sort("published_at", 1).to_list(200)
    out: List[Dict[str, Any]] = []
    for doc in docs:
        at = cadence_at(prefs, doc.get("published_at"))
        if at is None or at == OFF or (at == EACH and current["cadence"] != DAILY):
            continue
        if user_id not in await care_update_audience(db, doc):
            continue
        eid = event_id(doc["id"])
        event = await db.task_events.find_one({"id": eid}, {"_id": 0, EACH_EMAILED: 1, "dispatched_at": 1}) or {}
        if user_id in (event.get(EACH_EMAILED) or []):
            # Noted for an email of its own. Taken over only while the email has not
            # gone (event still held), the reader is on "daily" and none was taken.
            if event.get("dispatched_at") or current["cadence"] != DAILY or \
                    await each_email_taken(db, eid, user_id, doc.get("barn_id")):
                continue
            claimed = await db.task_events.update_one(
                {"id": eid, "dispatched_at": {"$exists": False}, EACH_EMAILED: user_id},
                {"$pull": {EACH_EMAILED: user_id}, "$addToSet": {DIGEST_CLAIMED: user_id}})
            if not claimed.modified_count:
                continue
        horse = await db.horses.find_one({"id": doc.get("horse_id")}, {"_id": 0, "name": 1}) or {}
        out.append({"owner_update_id": doc["id"], "horse_id": doc.get("horse_id"),
                    "horse_name": horse.get("name") or "your horse", "published_at": doc.get("published_at")})
    return out


def event_id(update_id: str) -> str:
    return "oue_" + hashlib.sha256(f"owner_update\x1f{update_id}".encode()).hexdigest()[:32]


async def emit_care_update(db, doc: Dict[str, Any], actor_user_id: Optional[str]) -> Optional[str]:
    """One dispatcher event per published update, keyed by the update, so a
    repeated publish adds nothing. Returns the event id, or None when no one
    can read it."""
    audience = await care_update_audience(db, doc)
    if not audience:
        return None
    horse = await db.horses.find_one({"id": doc.get("horse_id")}, {"_id": 0, "name": 1}) or {}
    eid = event_id(doc["id"])
    event = {
        "id": eid, "tenant_id": TENANT, "barn_id": doc.get("barn_id"), "event_type": EVENT_TYPE, "category": CATEGORY,
        "occurred_at": doc.get("published_at") or datetime.now(timezone.utc).isoformat(),
        "actor_user_id": actor_user_id, "subject_horse_ids": [doc.get("horse_id")],
        "recipient_user_ids": audience,
        "payload_snapshot": {"title": f"New update about {horse.get('name') or 'your horse'}", "owner_update_id": doc["id"],
                             "priority": "routine"},
    }
    await db.task_events.update_one({"id": eid}, {"$setOnInsert": event}, upsert=True)
    return eid
