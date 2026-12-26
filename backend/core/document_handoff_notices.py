"""Each person a provider names on a document handoff is told, in the app and by email (FF-26-R006; the founder's
answer of 24 Dec 2026: "in app and via email"). Behind ``PROVIDER_FEATURES=document_handoff``, as the handoff is.

``tell`` runs once the handoff is stored (``provider_document_handoffs.create``), and nothing here undoes it: a notice
or an email that fails is logged, its outcome is kept on the handoff (``notice``), and the handoff stands.

Who is told: the people the handoff names whom its read path admits now (``provider_document_handoffs._connected``, the
check every read makes), so never anyone it doesn't name, never the provider, and never someone named who would find
nothing there (a person the owner removed from the horse, say). The create route refuses a minor, or a student whose
age isn't recorded, as a recipient, and the read path refuses one too, so neither is told.

The bell: one row per handoff and person, under a stable id, written through ``in_app_notices`` (the one writer of
bell rows). It names the provider, the purpose as the received list shows it (with the provider's note) and the horse,
and ``notification_links`` opens the horse's page where that person reads the documents.

The email: through ``minor_communication.resolve_delivery_recipients`` (the chokepoint every email to a user takes),
with the person's own email switch (``email_enabled``) honoured; someone with no address on file gets none. The same
words, with the provider's own (their name, the horse's name, the note) escaped in the HTML.
"""
from __future__ import annotations

import html
import logging
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from core import provider_document_handoffs as handoffs

log = logging.getLogger(__name__)

EVENT_TYPE = "provider_document_handoff.received"
CATEGORY = "document_handoff"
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


async def _email(db, handoff: Dict[str, Any], provider: Dict[str, Any], readers: List[str],
                 said: Dict[str, str]) -> Dict[str, int]:
    """Each reader's email, through the delivery chokepoint. Counts by outcome: the mailer's status (``sent``,
    ``error``, ``unknown``, ...), ``failed`` for a send that raised, and each reason the chokepoint held one."""
    import email_look
    from core.minor_communication import resolve_delivery_recipients
    from mailer import send as send_email
    counts: Dict[str, int] = {}
    # The provider's barn is their own workspace: the minor rules are asked in the barn the handoff was made in, as
    # create() asked them.
    actor = {**provider, "barn_id": handoff.get("barn_id")}
    resolution = await resolve_delivery_recipients(db, channel="email", recipient_user_ids=readers,
                                                   source={"kind": "document_handoff", "id": handoff["id"]},
                                                   actor_user=actor, off_switches=("email_enabled",))
    for held in resolution.get("held") or []:
        reason = str(held.get("reason") or "held")
        counts[reason] = counts.get(reason, 0) + 1
    esc = {k: html.escape(v) for k, v in said.items()}
    text = (f"{said['provider']} sent you documents for {said['horse']} ({said['purpose']}).\n\n"
            f"Open EquineSync to read them on {said['horse']}'s page.\n\n— EquineSync")
    body = email_look.message(f"<p>{esc['provider']} sent you documents for {esc['horse']} ({esc['purpose']}).</p>"
                              f"<p>Open EquineSync to read them on {esc['horse']}'s page.</p>"
                              f"<p>— {email_look.WORDMARK}</p>")
    for delivery in resolution.get("deliveries") or []:
        try:
            result = await send_email(to=delivery["address"], subject=f"EquineSync · {said['title']}", text=text,
                                      html=body, preserve_ambiguity=True)  # a timeout after acceptance is "unknown"
            status = str((result or {}).get("status") or "unknown")
        except Exception:  # noqa: BLE001 - the handoff and its bell stand; the count says an email failed
            log.exception("document handoff email for %s failed", handoff.get("id"))
            status = "failed"
        counts[status] = counts.get(status, 0) + 1
    return counts


async def tell(db, handoff: Dict[str, Any], provider: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """Tell each reader the handoff names, in the app and by email, and keep the outcome on the handoff. Never raises:
    the handoff is already stored. None while the switch is off."""
    if not handoffs.enabled():
        return None
    now = datetime.now(timezone.utc).isoformat()
    outcome: Dict[str, Any] = {"at": now, "told": 0, "in_app": 0, "in_app_failed": 0, "email": {}}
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
            outcome["email"] = await _email(db, handoff, provider, readers, said)
    except Exception:  # noqa: BLE001 - the handoff stands; the outcome below shows what is missing
        log.exception("document handoff notices for %s failed", handoff.get("id"))
        outcome["error"] = True
    try:
        await db[handoffs.COLLECTION].update_one({"id": handoff["id"]}, {"$set": {"notice": outcome}})
    except Exception:  # noqa: BLE001 - the notices went (or not) whatever this record says
        log.exception("recording document handoff notice outcome for %s failed", handoff.get("id"))
    return outcome
