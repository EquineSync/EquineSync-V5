"""Trainers see their clients' tack and recommend tack to them (founder B7, 28 Oct, phase 2).

Behind ``FACILITY_FEATURES=tack_recommendations`` (with ``owner_tack``, whose list it
reads and adds to); off by default.

Founder, 28 Oct 2026 (facilities-B7-slice-plan.md): "Trainers need to be able to
send tack recommendations with links to purchase, and if owner decides to purchase
tack should be automatically added to the owner's inventory. Trainers should be
able to view their client's tack as well, so the trainer may confirm the owner has
all the needed items for training and independent riding." A purchase link is "a
plain link labelled as an outside site, with no tracking or affiliate tags added",
validated as https and never fetched by the server.

* Who advises: the horse's trainer (on that trainer's roster) or barn management.
* Whose tack they see: the horse's owners that the horse-care message path would
  reach (core/message_recipients.recipient_scope): a minor owner only when a
  verified guardian stands for them, never through an account link. Name,
  category and condition; never the owner's notes. Read only.
* A recommendation is this module's own record (who, item, link, horse, owner,
  status). Its notice is a horse-care message through Communications' shared,
  minor-safe path (send_message_once over compose_message), sent once; whatever
  that path answers is kept on the record as the notice outcome.
* The record is seen and answered only by the people its message actually
  reached (its audience: the owner, or for a minor the guardians the message
  path chose, never the child when the rule is guardian-only). A notice the
  path refused or that was not sent shows the record to nobody but the sender.
  An unexpected failure during the send is settled at once: the message either
  was stored (sent) or not (not_sent); nothing is left open. A send answered
  "not sent" (503 ``message_not_sent``) reads not_sent. A send whose answer was
  lost (503 ``message_send_unknown``: the message may have been stored) reads
  unknown, never a final refused, so a replay of the same create settles it
  from the message path's receipt (FF-31-R012 PR 2).
* Someone in the audience marks it bought (the item joins the owner's tack
  list, once) or not needed. Nothing is ordered, charged or reserved.
"""
from __future__ import annotations

import hashlib
import json
import logging
import re
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from fastapi import HTTPException
from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError

from core.communication_commands import OUTCOME_NOT_SENT, OUTCOME_UNKNOWN
from core.tenancy import resolve_barn_id

logger = logging.getLogger(__name__)

FEATURE = "tack_recommendations"
COLLECTION = "tack_recommendations"
STATUSES = ("open", "bought", "not_needed")
MAX_URL = 500
_REQUEST_ID = re.compile(r"^[A-Za-z0-9_-]{6,128}$")
# Parameters that only track or pay for the click; they are removed, never added (founder, 28 Oct).
_TRACKING = re.compile(r"^(utm_.*|gclid|fbclid|msclkid|mc_cid|mc_eid|igshid|tag|ref|ref_.*|aff.*|affiliate.*|"
                       r"irclickid|clickid|campaign.*|partner.*)$", re.I)
_indexed: set = set()


def enabled() -> bool:
    from core import facility_features
    return facility_features.enabled(FEATURE) and facility_features.enabled("owner_tack")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _role(user: Dict[str, Any]) -> str:
    return str(user.get("role") or "").strip().lower()


def _text(value: Any, field: str, limit: int, required: bool = False) -> Optional[str]:
    if value is None or (isinstance(value, str) and not value.strip()):
        if required:
            raise HTTPException(422, f"{field} is required.")
        return None
    if not isinstance(value, str) or len(value.strip()) > limit:
        raise HTTPException(422, f"{field} is text of at most {limit} characters.")
    return value.strip()


def purchase_link(value: Any) -> Optional[Dict[str, str]]:
    """An outside shop link: https, no credentials, no control characters, tracking and
    affiliate parameters removed. Never fetched."""
    if value is None or (isinstance(value, str) and not value.strip()):
        return None
    if not isinstance(value, str) or len(value) > MAX_URL or any(ord(c) < 33 or ord(c) == 127 for c in value.strip()):
        raise HTTPException(422, f"purchase_url is one https web address of at most {MAX_URL} characters.")
    parts = urlsplit(value.strip())
    if parts.scheme.lower() != "https" or not parts.hostname or "." not in parts.hostname \
            or parts.username or parts.password:
        raise HTTPException(422, "purchase_url must be an https web address without a user name or password.")
    query = [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True) if not _TRACKING.match(k)]
    clean = urlunsplit(("https", parts.netloc.lower(), parts.path, urlencode(query), ""))
    return {"url": clean, "site": parts.hostname.lower().removeprefix("www.")}


async def _ensure_indexes(db) -> None:
    if id(db) in _indexed:
        return
    await db[COLLECTION].create_index([("from_user_id", 1), ("create_request_id", 1)], unique=True, name="tack_rec_request")
    await db[COLLECTION].create_index([("owner_user_id", 1), ("status", 1)], name="tack_rec_owner")
    _indexed.add(id(db))


async def _advisor(db, user: Dict[str, Any], horse_id: Any) -> str:
    """The horse's trainer (on their roster) or barn management; returns the barn id."""
    if not isinstance(horse_id, str) or not horse_id.strip():
        raise HTTPException(422, "horse_id is required.")
    barn_id = resolve_barn_id(user)
    from core.horse_scope import horse_read_filter
    # The same fence as the horse ledger: a removed custodian is told the horse does not exist (FD-2026-09-09-27).
    horse = await db.horses.find_one(horse_read_filter(user, {"id": horse_id, "archived_at": {"$exists": False}}), {"_id": 0, "id": 1})
    if not horse:
        raise HTTPException(404, "Horse not found")
    from core import barn_scope
    if barn_scope.is_barn_management(user):
        return barn_id
    if _role(user) == "trainer":
        from core import community_help as ch
        if horse_id in await ch.trainer_roster_horse_ids(db, barn_id, user.get("id"), "recommend"):
            return barn_id
    raise HTTPException(403, "Only this horse's trainer or barn management advises on its owners' tack.")


async def _owner_contacts(db, user: Dict[str, Any], horse_id: str):
    """The horse's owners the horse-care message path would reach (a minor only through a verified guardian)."""
    from core.message_recipients import recipient_scope
    scope = await recipient_scope(db, user, horse_id)
    return scope, [c for c in scope["contacts"] if c.get("relation") == "owner"]


async def client_tack(db, user: Dict[str, Any], horse_id: str) -> Dict[str, Any]:
    await _advisor(db, user, horse_id)
    from core import owner_tack
    scope, owners = await _owner_contacts(db, user, horse_id)
    out = []
    for owner in owners:
        rows = await db[owner_tack.COLLECTION].find({"owner_user_id": owner["user_id"], "archived_at": {"$exists": False}},
                                                    {"_id": 0, "id": 1, "name": 1, "category": 1, "condition": 1}
                                                    ).sort("name", 1).to_list(500)
        out.append({"user_id": owner["user_id"], "name": owner.get("name"), "items": rows})
    from core.horse_documents import owner_user_ids
    horse = await db.horses.find_one({"id": horse_id}, {"_id": 0})
    shown = {o["user_id"] for o in owners}
    return {"horse": scope["horse"], "owners": out,
            # Owners the path would not reach (a minor without a verified guardian, a restriction): counted, not named.
            "owners_not_shown": len([u for u in owner_user_ids(horse or {}) if u not in shown])}


def view(row: Dict[str, Any]) -> Dict[str, Any]:
    return {k: row.get(k) for k in ("id", "horse_id", "horse_name", "owner_user_id", "owner_name", "from_user_id", "from_name",
                                    "item_name", "category", "note", "purchase_url", "purchase_site", "status",
                                    "owner_tack_item_id", "notice", "created_at", "updated_at", "version", "decided_by")}


def _fingerprint(body: Dict[str, Any]) -> str:
    keep = {k: body.get(k) for k in ("horse_id", "owner_user_id", "item_name", "category", "note", "purchase_url")}
    return hashlib.sha256(json.dumps(keep, sort_keys=True, default=str).encode()).hexdigest()


_OUTCOMES = {(404, None): "sender_not_authorized", (409, "command_pending"): "already_attempted",
             (403, "COMMUNICATION_BLOCKED"): "blocked_guardian_required",
             (403, "STUDENT_WORKFLOW_BLOCKED"): "blocked_guardian_setup",
             (403, "AUTHORIZATION_CHANGED_RETRY"): "authorization_changed_retry",
             (403, "guardian_contact_restriction"): "blocked_contact_restriction",
             # FF-31-R012 PR 2: every send with a request id stores in one transaction, which answers these. Nothing was
             # stored (Q8: as the notice read before); or the answer was lost, so a replay settles it (resolve_notice).
             (503, OUTCOME_NOT_SENT): "not_sent", (503, OUTCOME_UNKNOWN): "unknown"}


async def _audience(db, message_id: Optional[str], rec: Dict[str, Any]) -> List[str]:
    """Who the sent message actually reached (the stored message, not its public projection),
    never the sender, and never a minor the path addressed guardian-only."""
    if not message_id:
        return []
    msg = await db.messages.find_one({"id": message_id}, {"_id": 0, "participant_user_ids": 1, "guardian_user_ids": 1,
                                                          "to_user_id": 1, "recipient_rule": 1}) or {}
    ids = set(msg.get("participant_user_ids") or []) | set(msg.get("guardian_user_ids") or []) | {msg.get("to_user_id")}
    ids.discard(rec.get("from_user_id"))
    ids.discard(None)
    if msg.get("recipient_rule") == "guardian_only":
        ids.discard(rec.get("owner_user_id"))
    return sorted(ids)


async def _send_notice(db, user: Dict[str, Any], rec: Dict[str, Any], scope: Dict[str, Any], request, *,
                       subject: Optional[str] = None, lines: Optional[List[str]] = None) -> Dict[str, Any]:
    """One horse-care message through Communications' minor-safe path; its answer is the outcome.
    Consumable recommendations (core/consumable_recommendations.py) send theirs here too, with their own text."""
    from core.communication_commands import send_message_once
    from core.helpers import new_id
    from core.message_recipients import prepare_addressed_message
    from core.provider_messaging import compose_message
    if lines is None:
        lines = [f"{rec['from_name']} recommends {rec['item_name']} for {scope['horse'].get('name') or 'your horse'}."]
        if rec.get("note"):
            lines.append(rec["note"])
        if rec.get("purchase_url"):
            lines.append(f"Outside site ({rec['purchase_site']}): {rec['purchase_url']}")
        lines.append("Mark it bought or not needed in My tack. Nothing has been ordered.")
    if subject is None:
        subject = f"Tack recommendation for {scope['horse'].get('name') or 'your horse'}"
    body = {"horse_id": rec["horse_id"], "selected_recipient_ids": [rec["owner_user_id"]],
            "recipient_context_version": scope["context_version"],
            "subject": subject[:160],
            "body": "\n".join(lines)[:2000], "visibility": "owner_visible",
            "request_id": f"facility-rec-{rec['id']}", "facility_recommendation_id": rec["id"]}

    async def compose(db_, user_, doc, request_, *, new_id):
        return await compose_message(db_, user_, await prepare_addressed_message(db_, user_, doc), request_, new_id=new_id)
    try:
        sent = await send_message_once(db, user, body, request, new_id=new_id, compose=compose)
    except HTTPException as exc:
        code = exc.detail.get("code") if isinstance(exc.detail, dict) else None
        outcome = _OUTCOMES.get((exc.status_code, code)) or _OUTCOMES.get((exc.status_code, None)) or (
            "contacts_changed_retry" if exc.status_code == 409 else "refused")
        return {"outcome": outcome, "status": exc.status_code, "at": _now()}
    except Exception:
        # The compose has finished in this request, so the message either was stored or was not: settle it now.
        from core.communication_commands import request_key
        stored = await db.messages.find_one({"send_command_key": request_key(user, f"facility-rec-{rec['id']}", "message"),
                                             "from_user_id": user.get("id")}, {"_id": 0, "id": 1, "recipient_rule": 1})
        if stored:
            return {"outcome": "sent", "message_id": stored["id"], "recipient_rule": stored.get("recipient_rule"), "at": _now()}
        return {"outcome": "not_sent", "at": _now()}
    message = sent.get("message") if isinstance(sent, dict) and isinstance(sent.get("message"), dict) else sent
    return {"outcome": "sent", "message_id": (message or {}).get("id"),
            "recipient_rule": (message or {}).get("recipient_rule"), "at": _now()}


async def resolve_notice(db, user: Dict[str, Any], rec: Dict[str, Any], collection: str = COLLECTION) -> Optional[Dict[str, Any]]:
    """A record whose request stopped before its notice was stored (notice None): ask the message
    path's receipt on the next send of the same request. Returns the updated record if it changed."""
    if (rec.get("notice") or {}).get("outcome") not in (None, "unknown"):
        return None
    from core.communication_commands import message_receipt
    try:
        receipt = await message_receipt(db, user, f"facility-rec-{rec['id']}")
    except HTTPException:
        receipt = {"state": "missing"}
    if receipt.get("state") == "completed":
        message_id = (receipt.get("result") or {}).get("id")
        msg = await db.messages.find_one({"id": message_id}, {"_id": 0, "recipient_rule": 1}) or {}
        notice = {"outcome": "sent", "message_id": message_id, "recipient_rule": msg.get("recipient_rule"), "at": _now()}
    elif receipt.get("state") == "rejected":
        notice = {"outcome": "refused", "at": _now()}
    else:
        return None  # still pending: leave it unknown and hidden
    audience = await _audience(db, notice.get("message_id"), rec)
    # Only the first resolution writes (and is audited); a concurrent one finds it settled.
    return await db[collection].find_one_and_update(
        {"id": rec["id"], "$or": [{"notice": None}, {"notice.outcome": "unknown"}]},
        {"$set": {"notice": notice, "audience_user_ids": audience}}, projection={"_id": 0}, return_document=ReturnDocument.AFTER)


async def recommend(db, user: Dict[str, Any], body: Dict[str, Any], request=None) -> Dict[str, Any]:
    await _ensure_indexes(db)
    horse_id = body.get("horse_id")
    barn_id = await _advisor(db, user, horse_id)
    request_id = body.get("request_id")
    if not isinstance(request_id, str) or not _REQUEST_ID.match(request_id):
        raise HTTPException(422, "request_id is 6 to 128 letters, digits, '-' or '_'.")
    fingerprint = _fingerprint(body)
    prior = await db[COLLECTION].find_one({"from_user_id": user.get("id"), "create_request_id": request_id}, {"_id": 0})
    if prior:
        if prior.get("create_fingerprint") != fingerprint:
            raise HTTPException(409, {"code": "request_id_reused", "message": "That request id was already used for a different recommendation."})
        resolved = await resolve_notice(db, user, prior)
        return {**view(resolved or prior), "replayed": True, "resolved": bool(resolved)}
    from core import owner_tack
    item_name = _text(body.get("item_name"), "item_name", 120, required=True)
    category = body.get("category") if body.get("category") in owner_tack.CATEGORIES else "other"
    note = _text(body.get("note"), "note", 1000)
    link = purchase_link(body.get("purchase_url"))
    scope, owners = await _owner_contacts(db, user, horse_id)
    owner = next((o for o in owners if o["user_id"] == body.get("owner_user_id")), None)
    if owner is None:
        raise HTTPException(409, {"code": "no_eligible_contact",
                                  "message": "That owner cannot be reached about this horse (for example a minor without a verified guardian)."})
    now = _now()
    rec = {"id": f"trec_{uuid.uuid4().hex}", "kind": "tack", "barn_id": barn_id, "horse_id": horse_id,
           "horse_name": scope["horse"].get("name"), "owner_user_id": owner["user_id"], "owner_name": owner.get("name"),
           "from_user_id": user.get("id"), "from_name": user.get("full_name") or "Your trainer",
           "item_name": item_name, "category": category, "note": note,
           "purchase_url": (link or {}).get("url"), "purchase_site": (link or {}).get("site"),
           "status": "open", "owner_tack_item_id": None, "notice": None, "audience_user_ids": [], "version": 1,
           "created_at": now, "updated_at": now, "create_request_id": request_id, "create_fingerprint": fingerprint}
    try:
        await db[COLLECTION].insert_one(dict(rec))
    except DuplicateKeyError:
        return await recommend(db, user, body, request)
    notice = await _send_notice(db, user, rec, scope, request)
    audience = await _audience(db, notice.get("message_id"), rec) if notice.get("outcome") == "sent" else []
    saved = await db[COLLECTION].find_one_and_update({"id": rec["id"]}, {"$set": {"notice": notice, "audience_user_ids": audience}},
                                                     projection={"_id": 0}, return_document=ReturnDocument.AFTER)
    return {**view(saved or {**rec, "notice": notice}), "replayed": False, "resolved": False}


async def list_for(db, user: Dict[str, Any], sent: bool = False) -> List[Dict[str, Any]]:
    if sent:
        # What this person sent from the barn they are working in now.
        query = {"from_user_id": user.get("id"), "barn_id": resolve_barn_id(user)}
    else:
        # Only what the message path actually delivered to this person.
        query = {"audience_user_ids": user.get("id"), "notice.outcome": "sent"}
    rows = await db[COLLECTION].find(query, {"_id": 0}).sort("created_at", -1).to_list(200)
    if not sent:
        # A bought answer whose item could not be added at the time is finished on the next look.
        rows = [await _add_bought_quietly(db, r) for r in rows]
    return [view(r) for r in rows]


async def decide(db, user: Dict[str, Any], rec_id: str, body: Dict[str, Any]) -> Dict[str, Any]:
    """The owner marks a recommendation bought (it joins their tack list, once) or not needed."""
    reached = {"id": rec_id, "audience_user_ids": user.get("id"), "notice.outcome": "sent"}
    rec = await db[COLLECTION].find_one(reached, {"_id": 0})
    if not rec:
        raise HTTPException(404, "Recommendation not found")
    from core import guardian_lists
    if await guardian_lists.is_minor(db, user):
        # Founder B7-5: a minor keeps read access; their verified guardian answers and manages the list.
        raise HTTPException(403, "Your guardian answers recommendations for you.")
    if rec.get("owner_user_id") != user.get("id"):
        # Someone answering for the owner must still be their verified guardian now, not only when the message went.
        await guardian_lists.list_owner(db, user, rec.get("owner_user_id"), write=True)
    status = body.get("status")
    if status not in ("bought", "not_needed"):
        raise HTTPException(422, "status is bought or not_needed.")
    if rec["status"] == status:
        return {**view(await _add_bought(db, rec)), "changed": False}  # a resend changes nothing (finishes a missed add)
    if rec["status"] != "open":
        raise HTTPException(409, {"code": "already_decided", "message": "This recommendation was already answered.",
                                  "current": view(rec)})
    # Claim the answer first, so two people answering differently at once can never both act.
    now = _now()
    saved = await db[COLLECTION].find_one_and_update(
        {**reached, "status": "open"},
        {"$set": {"status": status, "decided_at": now, "updated_at": now,
                  "decided_by": {"id": user.get("id"), "name": user.get("full_name")}},
         "$inc": {"version": 1}}, projection={"_id": 0}, return_document=ReturnDocument.AFTER)
    if saved is None:
        current = await db[COLLECTION].find_one({"id": rec_id}, {"_id": 0})
        if current and current.get("status") == status:
            return {**view(await _add_bought(db, current)), "changed": False}
        raise HTTPException(409, {"code": "already_decided", "message": "This recommendation was already answered."})
    # The answer is recorded (and audited) even if adding the item fails now; the next look adds it.
    return {**view(await _add_bought_quietly(db, saved)), "changed": True}


async def _add_bought_quietly(db, rec: Dict[str, Any]) -> Dict[str, Any]:
    try:
        return await _add_bought(db, rec)
    except Exception:
        logger.exception("tack recommendation %s: bought item not added yet; the next look retries", rec.get("id"))
        return rec


async def _add_bought(db, rec: Dict[str, Any]) -> Dict[str, Any]:
    """A bought recommendation's item joins the owner's own list, once (whoever in the audience answered).
    Idempotent: a retry after a failure here adds it then."""
    if rec.get("status") != "bought" or rec.get("owner_tack_item_id"):
        return rec
    from core import owner_tack
    owner = {"id": rec["owner_user_id"], "full_name": rec.get("owner_name")}
    made = await owner_tack.create(db, owner, {"request_id": f"rec-{rec['id'][5:41]}", "name": rec["item_name"],
                                              "category": rec["category"], "condition": None,
                                              "notes": "Added from a recommendation", "kept_at_barn_id": None})
    return await db[COLLECTION].find_one_and_update({"id": rec["id"]}, {"$set": {"owner_tack_item_id": made["id"]}},
                                                    projection={"_id": 0}, return_document=ReturnDocument.AFTER) or rec
