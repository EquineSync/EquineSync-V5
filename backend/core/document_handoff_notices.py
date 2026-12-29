"""Each person a provider names on a document handoff is told, in the app and by email (FF-26-R006; the founder's
answer of 24 Dec 2026: "in app and via email"). Behind ``PROVIDER_FEATURES=document_handoff``, as the handoff is.

``tell`` runs once the handoff is stored (``provider_document_handoffs.create``), and nothing here undoes it: a notice
or an email that fails is logged, what was done is kept on the handoff (``notice``), and the handoff stands.

Who is told: the people the handoff names whom its read path admits now (``provider_document_handoffs._connected``, the
check every read makes), so never anyone it doesn't name, never the provider, and never someone named who would find
nothing there (a person the owner removed from the horse, say). The create route refuses a minor, or a student whose
age isn't recorded, as a recipient, and the read path refuses one too, so neither is told.

The bell: one row per handoff and person, under a stable id, written through ``in_app_notices`` (the one writer of
bell rows). It names the provider, the purpose as the received list shows it (with the provider's note) and the horse,
and ``notification_links`` opens the horse's page where that person reads the documents.

The email: one notification event per handoff, sent by the dispatcher (``notifications.dispatch_claimed``) in this
request, so it follows what every notification email follows: the person's email switch (``email_enabled``) and own
rule for this event type, their quiet hours (FF-29-R002, ``core/recipient_quiet_hours``: the email waits until the
window ends; the event is routine, never critical), the delivery chokepoint
(``minor_communication.resolve_delivery_recipients``; someone with no address on file gets none) and the delivery
ledger, which keeps each person's outcome and sends each person one email per event. When an email that waited is
sent, the read path is asked again (``current_readers``). The bell went out above, so the event is written with its
inbox delivered and the dispatcher sends only its email. The same words as the bell's, with the provider's own (their
name, the horse's name, the note) escaped in the HTML (``email_words``).

The event is written already claimed (``dispatch_claim``), so no drain pass takes it before this request sends it; if
this request stops first, the claim runs out and the drain sends it. Its id is fixed by the handoff, so a second write
of it adds nothing. It is kept apart from the task engine's tenant (``TENANT``), as message and restock notices are,
so a horse's timeline, staff activity and the task analytics never list it.
"""
from __future__ import annotations

import html
import logging
import os
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

from core import provider_document_handoffs as handoffs

log = logging.getLogger(__name__)

EVENT_TYPE = "provider_document_handoff.received"
CATEGORY = "document_handoff"
TENANT = "document_handoff_notices"
# As frontend/src/components/DocumentHandoffsReceived.jsx (PURPOSE_LABEL) shows a handoff to its recipients.
PURPOSE_LABEL = {"visit_results": "Visit results", "certificate": "Certificate",
                 "care_instructions": "Care instructions", "follow_up": "Follow-up", "other": "Other"}


def _plain(value: Any, fallback: str) -> str:
    """One line of the provider's words: whitespace (a line break included) collapsed, so a name can't break the
    subject line."""
    return " ".join(str(value or "").split()) or fallback


def words(handoff: Dict[str, Any]) -> Dict[str, str]:
    """The notice's words, from what the handoff stored: the provider, the purpose and the horse."""
    provider = _plain(handoff.get("provider_name"), "A provider")
    horse = _plain(handoff.get("horse_name"), "a horse")
    purpose = PURPOSE_LABEL.get(handoff.get("purpose"), "Documents")
    note = _plain(handoff.get("purpose_note"), "")
    if note:
        purpose = f"{purpose}: {note}"
    return {"provider": provider, "horse": horse, "purpose": purpose,
            "title": f"New documents from {provider}"[:200], "summary": f"{purpose} · {horse}"[:300]}


def notice_id(handoff_id: str, user_id: str) -> str:
    return "ntf_" + uuid.uuid5(uuid.NAMESPACE_URL, f"{handoff_id}|received|{user_id}").hex


def event_id(handoff_id: str) -> str:
    return "pdhn_" + uuid.uuid5(uuid.NAMESPACE_URL, f"{handoff_id}|received").hex


def is_handoff_event(event_type: Any) -> bool:
    return event_type == EVENT_TYPE


def email_words(said: Dict[str, Any]) -> tuple:
    """The email's subject, text and HTML, from the words the event stores (``words``): the provider's own escaped in
    the HTML."""
    import email_look
    said = {k: str(said.get(k) or "") for k in ("provider", "horse", "purpose", "title")}
    esc = {k: html.escape(v) for k, v in said.items()}
    text = (f"{said['provider']} sent you documents for {said['horse']} ({said['purpose']}).\n\n"
            f"Open EquineSync to read them on {said['horse']}'s page.\n\n— EquineSync")
    body = email_look.message(f"<p>{esc['provider']} sent you documents for {esc['horse']} ({esc['purpose']}).</p>"
                              f"<p>Open EquineSync to read them on {esc['horse']}'s page.</p>"
                              f"<p>— {email_look.WORDMARK}</p>")
    return f"EquineSync · {said['title']}", text, body


def actor_at_barn(actor: Optional[Dict[str, Any]], event: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """The provider as the email's sender, at the barn the handoff was made in: the provider's barn is their own
    workspace, and the minor rules are asked in the handoff's barn, as create() asked them."""
    if not actor or not event.get("barn_id"):
        return actor
    return {**actor, "barn_id": event["barn_id"]}


async def current_readers(db, event: Dict[str, Any]) -> List[str]:
    """The people the event names whom the handoff's read path admits now: asked when the email is sent, so someone
    removed from the horse while their email waited for their quiet hours is not sent it."""
    snap = event.get("payload_snapshot") or {}
    handoff = await db[handoffs.COLLECTION].find_one({"id": snap.get("handoff_id"), "barn_id": event.get("barn_id")},
                                                     {"_id": 0})
    if not handoff:
        return []
    named = set(event.get("recipient_user_ids") or [])
    return [uid for uid in await _readers(db, handoff) if uid in named]


async def _readers(db, handoff: Dict[str, Any]) -> List[str]:
    """The people the handoff names whom its read path admits now."""
    return [uid for uid in handoff.get("recipient_user_ids") or []
            if uid != handoff.get("provider_user_id") and await handoffs._connected(db, {"id": uid}, handoff)]


async def _bell(db, handoff: Dict[str, Any], uid: str, said: Dict[str, str], now: str) -> bool:
    from core import in_app_notices  # call time: harnesses stub core modules
    row_id = notice_id(handoff["id"], uid)
    result = await in_app_notices.update_one(db, {"id": row_id}, {"$setOnInsert": {
        "id": row_id, "user_id": uid, "event_id": handoff["id"], "event_type": EVENT_TYPE, "category": CATEGORY,
        "barn_id": handoff.get("barn_id"), "title": said["title"], "summary": said["summary"], "task_id": None,
        "subject_horse_ids": [handoff["horse_id"]] if handoff.get("horse_id") else [], "occurred_at": now,
        "read_at": None, "created_at": now}}, upsert=True)
    return in_app_notices.outcome(result) != in_app_notices.HELD


def _mail() -> Optional[Dict[str, Any]]:
    """The dispatcher's mail handle, as its own passes have it (``core/lifespan.py``, ``notifications.manual_drain``):
    none where ``DISABLE_NOTIFICATIONS`` switches the dispatcher off, so the email stays off there as every
    notification email does (the delivery ledger, when on, records it as not configured)."""
    if os.environ.get("DISABLE_NOTIFICATIONS", "").lower() in ("1", "true", "yes"):
        return None
    import mailer
    return {"send": mailer.send, "render": mailer.render}


async def _email(db, handoff: Dict[str, Any], provider: Dict[str, Any], readers: List[str], said: Dict[str, str],
                 bells: int) -> Dict[str, Any]:
    """The readers' email: one notification event, written claimed and sent now by the dispatcher. Returns the event's
    id and whether this call wrote it (a second write of the same handoff's event adds nothing and sends nothing)."""
    import notifications
    eid = event_id(handoff["id"])
    now = notifications._now()
    event = {
        "_id": eid, "id": eid, "tenant_id": TENANT, "barn_id": handoff.get("barn_id"), "event_type": EVENT_TYPE,
        "category": CATEGORY, "occurred_at": notifications._iso(now), "actor_user_id": provider.get("id"),
        "subject_horse_ids": [handoff["horse_id"]] if handoff.get("horse_id") else [], "recipient_user_ids": readers,
        "payload_snapshot": {**{k: said[k] for k in ("title", "summary", "provider", "horse", "purpose")},
                             "handoff_id": handoff["id"], "priority": "routine"},
        # The bell went out above, row by row: the dispatcher sends only the email.
        "inbox_delivered_at": notifications._iso(now), "dispatched_channels": ["inbox"] if bells else [],
        "dispatch_claim": {"token": notifications._new_id(),
                           "until": notifications._iso(now + timedelta(seconds=notifications.CLAIM_LEASE_SECONDS))},
    }
    from pymongo.errors import DuplicateKeyError
    try:
        written = await db.task_events.update_one({"_id": eid}, {"$setOnInsert": event}, upsert=True)
    except DuplicateKeyError:
        return {"event_id": eid, "written": False}   # the same handoff's event, written at this moment by another call
    if getattr(written, "upserted_id", None) is None:
        return {"event_id": eid, "written": False}
    stored = {k: v for k, v in event.items() if k != "_id"}
    await notifications.dispatch_claimed(db, stored, _mail())
    return {"event_id": eid, "written": True}


async def tell(db, handoff: Dict[str, Any], provider: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """Tell each reader the handoff names, in the app and by email, and keep the outcome on the handoff. Never raises:
    the handoff is already stored. None while the switch is off."""
    if not handoffs.enabled():
        return None
    now = datetime.now(timezone.utc).isoformat()
    outcome: Dict[str, Any] = {"at": now, "told": 0, "in_app": 0, "in_app_failed": 0, "email": None}
    try:
        readers = await _readers(db, handoff)
        outcome["told"] = len(readers)
        said = words(handoff)
        for uid in readers:
            try:
                outcome["in_app" if await _bell(db, handoff, uid, said, now) else "in_app_failed"] += 1
            except Exception:  # noqa: BLE001 - one person's bell never stops the others' or the emails
                log.exception("document handoff notice for %s failed", handoff.get("id"))
                outcome["in_app_failed"] += 1
        if readers:
            outcome["email"] = await _email(db, handoff, provider, readers, said, outcome["in_app"])
    except Exception:  # noqa: BLE001 - the handoff stands; the outcome below shows what is missing
        log.exception("document handoff notices for %s failed", handoff.get("id"))
        outcome["error"] = True
    try:
        await db[handoffs.COLLECTION].update_one({"id": handoff["id"]}, {"$set": {"notice": outcome}})
    except Exception:  # noqa: BLE001 - the notices went (or not) whatever this record says
        log.exception("recording document handoff notice outcome for %s failed", handoff.get("id"))
    return outcome
