"""
Notification dispatcher.

Phase 1 design (per /app/memory/TASK_ENGINE_ARCHITECTURE.md §5):
- TaskEvent rows are written by the engine inside the completion transaction.
- A polling loop in this module picks up un-dispatched events and fans them
  out to registered channel handlers (in-app inbox, email; push deferred).
- Per-user `notification_preferences` document gates each channel × category.
- Marks each event row with `dispatched_at` so we never double-send, and
  claims each row before sending so two drains (the loop, the manual drain,
  or a second worker) never deliver the same event twice.

When MongoDB change streams become available (replica set), swap the poll
for `db.task_events.watch()` without touching the route layer.
"""
from __future__ import annotations

import asyncio
import base64
import copy
import hmac
import contextvars
import hashlib
import html
import logging
import inspect
import os
import re
from datetime import datetime, timezone, timedelta
from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError
from typing import Any, Dict, List, Optional

import httpx
from fastapi import APIRouter, Depends, Form, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

import email_look
from core import audit
from core import fcm_push
from core.account_memberships import PRINCIPAL_STATUS_PROJECTION, principal_is_current

logger = logging.getLogger(__name__)
_no_barn_events = 0

POLL_INTERVAL_SECONDS = int(os.environ.get("NOTIFY_POLL_SECONDS", "10"))
BATCH_SIZE = int(os.environ.get("NOTIFY_BATCH_SIZE", "50"))
MAX_DISPATCH_ATTEMPTS = int(os.environ.get("NOTIFY_MAX_ATTEMPTS", "3"))
# A claim outlives one event's dispatch; a drain that dies mid-send frees its
# events for another pass once the lease ends.
CLAIM_LEASE_SECONDS = int(os.environ.get("NOTIFY_CLAIM_LEASE_SECONDS", "300"))
# How long dispatch_now waits for a pass that holds its event. A dispatch takes
# moments, so running out means that pass is stuck, and the lease frees the event.
DISPATCH_WAIT_SECONDS = int(os.environ.get("NOTIFY_DISPATCH_WAIT_SECONDS", "5"))
DISPATCH_WAIT_STEP_SECONDS = 0.05
EXPO_PUSH_SEND_URL = "https://exp.host/--/api/v2/push/send"
PUSH_TOKEN_COLLECTION = "push_device_tokens"
PUSH_SEND_COLLECTION = "push_send_attempts"
# FF-01-R010 item 6: one push proof per request id, so a retry after a lost
# answer replays the result instead of buzzing the phone again.
PUSH_PROOF_REQUEST_COLLECTION = "push_proof_requests"
PUSH_PROOF_STALE_CLAIM = timedelta(minutes=2)
# Answered to a retry whose earlier send may have reached the phone (the provider
# call failed mid-request). The card starts a new request id on it.
PUSH_PROOF_UNKNOWN_DETAIL = "The earlier proof notification may already have reached your phone. Press Send again to send a new one."
PUSH_PROOF_TITLE = "EquineSync"
PUSH_PROOF_BODY = "Urgent barn update. Please open EquineSync for details."
PUSH_PROOF_DATA = {"type": "founder_push_proof", "privacy": "generic"}


def _require_generic_push(title, body, data):
    """FF-48-R003: a locked phone shows only a generic preview (core/lock_screen). Checked before anything is
    sent or recorded, on every push path; a refusal names nothing it refused."""
    from core.lock_screen import NotGeneric, require_generic
    try:
        require_generic(title, body, data)
    except NotGeneric:
        raise HTTPException(500, "push_not_generic") from None

# FD-2026-10-09-53: SMS is EquineSync's urgent channel, matching the A2P
# campaign registered for emergency notifications. Reminders, digests,
# invites and support stay email and in-app; the wording promises no more.
SMS_CONSENT_LANGUAGE = (
    "Yes, I agree to receive urgent and emergency text messages from "
    "EquineSync about the horses and barns on my account: incidents, "
    "escalated alerts, missed critical care, and time-sensitive barn "
    "coordination, including guardian/parent notices when applicable. "
    "Message frequency varies with urgent operational needs. Message and "
    "data rates may apply. Reply STOP to opt out. Reply HELP for help."
)
SMS_HELP_MESSAGE = (
    "EquineSync: For help, sign in to EquineSync or contact support at "
    "https://www.equine-sync.com/support. Reply STOP to opt out."
)
SMS_OPTOUT_MESSAGE = (
    "EquineSync: You are opted out of SMS messages. Reply START to opt back in."
)
SMS_OPTIN_MESSAGE = (
    "EquineSync: You are now opted in to receive EquineSync urgent and "
    "emergency text messages. Message frequency varies. Message and data "
    "rates may apply. Reply HELP for help. Reply STOP to opt out."
)
PRIVACY_SAFE_PROOF_MESSAGE = (
    "EquineSync: A time-sensitive barn coordination update is available for "
    "your account. Please sign in to EquineSync for details. Reply STOP to opt "
    "out or HELP for help."
)

# Defaults: which event_type × category should ship by channel, when a user
# has no explicit preferences saved.
DEFAULT_INBOX_RULES = {
    # event_type -> set of categories (or "*" for all)
    "task.completed": {"medication", "farrier", "vet", "rehab"},
    "task.skipped":   {"medication", "vet"},
    "task.voided":    {"medication", "vet"},
}
DEFAULT_EMAIL_RULES = {
    # email is intentionally narrower to avoid noise
    "task.skipped":   {"medication"},
    "task.voided":    {"medication"},
}


# ---------- Pydantic models ----------

class NotificationPrefsIn(BaseModel):
    model_config = ConfigDict(extra="allow")

    inbox_enabled: bool = True
    email_enabled: bool = True
    push_enabled: bool = False
    digest_enabled: bool = True  # the digest and recap: anyone a horse's record names as an adult owner
    # event_type -> categories list ([] = none, ["*"] = all)
    inbox_rules: Optional[dict] = None
    email_rules: Optional[dict] = None


class OwnerUpdateEmailIn(BaseModel):
    """FF-29-R009: daily digest (default), each update, or off."""
    model_config = ConfigDict(extra="forbid")
    cadence: str = Field(pattern="^(daily|each|off)$")


class QuietHoursIn(BaseModel):
    """FF-29-R002: follow the barn's quiet hours, or keep your own."""
    model_config = ConfigDict(extra="forbid")
    source: str = Field(pattern="^(barn|own)$")
    enabled: bool = False
    start: Optional[str] = Field(default=None, max_length=5)
    end: Optional[str] = Field(default=None, max_length=5)
    timezone: Optional[str] = Field(default=None, max_length=64)


class PushTokenDisableIn(BaseModel):
    """F-37-1 (13 Oct 2026): a sign-out names its own device so only that
    device's token is disabled. With no body (the web, which registers no
    device) every enabled token of the account is disabled, as before."""
    device_id: Optional[str] = None


class PushProofIn(BaseModel):
    """Optional: the card's id for one send intent, kept across an unknown-outcome retry."""
    model_config = ConfigDict(extra="forbid")
    request_id: Optional[str] = Field(None, min_length=8, max_length=80, pattern=r"^[A-Za-z0-9_.:-]+$")


class PushTokenIn(BaseModel):
    """A device push registration.

    ``provider`` is ``expo`` (the retired proof harness; ``expo_push_token``
    must be Expo-shaped) or ``fcm`` (the Capacitor shell, FD-2026-09-11-02;
    ``push_token`` is a Firebase Cloud Messaging registration token). The
    server stores a hash beside the token and never echoes the token.
    """
    provider: str = Field(default="expo", max_length=16)
    expo_push_token: Optional[str] = Field(default=None, min_length=20, max_length=256)
    push_token: Optional[str] = Field(default=None, min_length=1, max_length=4096)
    platform: str = Field(..., min_length=2, max_length=32)
    device_id: Optional[str] = Field(default=None, max_length=128)
    permission_status: Optional[str] = Field(default=None, max_length=64)
    enabled: bool = True

    @field_validator("provider")
    @classmethod
    def valid_provider(cls, value):  # noqa: N805
        provider = value.strip().lower()
        if provider not in {"expo", "fcm"}:
            raise ValueError("Unsupported push provider")
        return provider

    @field_validator("expo_push_token")
    @classmethod
    def valid_expo_token(cls, value):  # noqa: N805
        if value is None:
            return None
        token = value.strip()
        if not (
            token.startswith("ExponentPushToken[")
            or token.startswith("ExpoPushToken[")
        ):
            raise ValueError("Invalid Expo push token")
        return token

    @field_validator("platform")
    @classmethod
    def normalize_platform(cls, value):  # noqa: N805
        platform = value.strip().lower()
        if platform not in {"ios", "android"}:
            raise ValueError("Unsupported push platform")
        return platform

    @model_validator(mode="after")
    def token_matches_provider(self):
        if self.provider == "expo":
            if not self.expo_push_token:
                raise ValueError("expo_push_token is required for the expo provider")
        else:
            token = (self.push_token or "").strip()
            if not fcm_push.valid_fcm_token(token):
                raise ValueError("Invalid Firebase Cloud Messaging token")
            self.push_token = token
        return self

    @property
    def token(self) -> str:
        return self.expo_push_token if self.provider == "expo" else (self.push_token or "")


class SmsConsentIn(BaseModel):
    sms_enabled: bool
    phone_number: Optional[str] = None
    source: str = "contact_preferences"


class SmsProofSendIn(BaseModel):
    phone_number: Optional[str] = None
    message: Optional[str] = None


# ---------- helpers ----------

def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat()


def _new_id() -> str:
    import uuid
    return str(uuid.uuid4())


def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _redact_token_hash(token: str) -> str:
    return _token_hash(token)[:12]


def _expo_ticket_diagnostics(ticket: object) -> dict:
    if not isinstance(ticket, dict):
        return {}

    details = ticket.get("details")
    diagnostics = {
        "ticket_error": ticket.get("message") or ticket.get("error"),
    }
    if isinstance(details, dict):
        diagnostics["ticket_details_error"] = details.get("error")
    return {key: value for key, value in diagnostics.items() if value}




def _hash_value(value: Optional[str]) -> Optional[str]:
    if not value:
        return None
    return hashlib.sha256(value.encode("utf-8")).hexdigest()[:16]


def _normalize_phone(value: Optional[str]) -> Optional[str]:
    if not value:
        return None
    raw = value.strip()
    if raw.startswith("+"):
        digits = "+" + re.sub(r"\D", "", raw)
    else:
        digits_only = re.sub(r"\D", "", raw)
        if len(digits_only) == 10:
            digits = "+1" + digits_only
        elif len(digits_only) == 11 and digits_only.startswith("1"):
            digits = "+" + digits_only
        else:
            digits = "+" + digits_only
    if not re.fullmatch(r"\+1\d{10}", digits):
        raise HTTPException(400, "Use a valid US mobile number")
    return digits


def _twiml(message: str) -> Response:
    escaped = (
        message.replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
    )
    return Response(
        content=f'<?xml version="1.0" encoding="UTF-8"?><Response><Message>{escaped}</Message></Response>',
        media_type="application/xml",
    )


def _is_sms_configured() -> bool:
    has_account = bool(os.environ.get("TWILIO_ACCOUNT_SID"))
    has_sender = bool(os.environ.get("TWILIO_MESSAGING_SERVICE_SID"))
    has_auth_token = bool(os.environ.get("TWILIO_AUTH_TOKEN"))
    has_api_key = bool(
        os.environ.get("TWILIO_API_KEY_SID")
        and os.environ.get("TWILIO_API_KEY_SECRET")
    )
    return has_account and has_sender and (has_api_key or has_auth_token)


def _twilio_basic_auth() -> tuple[str, str]:
    api_key = os.environ.get("TWILIO_API_KEY_SID")
    api_secret = os.environ.get("TWILIO_API_KEY_SECRET")
    if api_key and api_secret:
        return api_key, api_secret
    return os.environ["TWILIO_ACCOUNT_SID"], os.environ["TWILIO_AUTH_TOKEN"]


def _twilio_signature_validation_enabled() -> bool:
    return os.environ.get("TWILIO_VALIDATE_WEBHOOK_SIGNATURES", "false").lower() == "true"


def _twilio_signature_url(request: Request) -> str:
    configured_base = os.environ.get("TWILIO_WEBHOOK_BASE_URL")
    if configured_base:
        return f"{configured_base.rstrip('/')}{request.url.path}"
    return str(request.url)


def _expected_twilio_signature(url: str, params: dict[str, str], auth_token: str) -> str:
    data = url + "".join(f"{key}{params[key]}" for key in sorted(params))
    digest = hmac.new(
        auth_token.encode("utf-8"),
        data.encode("utf-8"),
        hashlib.sha1,
    ).digest()
    return base64.b64encode(digest).decode("utf-8")


def _require_urlencoded(request: Request) -> None:
    # These routes read a urlencoded form. A multipart request can name its own charset, and one that decodes to a value nothing can
    # encode failed here before the signature check.
    if not request.headers.get("content-type", "").lower().startswith("application/x-www-form-urlencoded"):
        raise HTTPException(415, "Send this as a urlencoded form")


async def _twilio_form_params(request: Request) -> dict[str, str]:
    form = await request.form()
    params: dict[str, str] = {}
    for key, value in form.multi_items():
        if isinstance(value, str):
            params[key] = value
    return params


def _validate_twilio_signature(request: Request, params: dict[str, str]) -> None:
    if not _twilio_signature_validation_enabled():
        return
    auth_token = os.environ.get("TWILIO_AUTH_TOKEN")
    if not auth_token:
        raise HTTPException(503, "Twilio webhook signature validation is not configured")
    provided = request.headers.get("X-Twilio-Signature", "")
    expected = _expected_twilio_signature(
        _twilio_signature_url(request),
        {key: value for key, value in params.items() if value is not None},
        auth_token,
    )
    if not hmac.compare_digest(provided.encode(), expected.encode()):  # on two strs it raises for a non-ASCII header
        raise HTTPException(403, "Invalid Twilio webhook signature")


def _sms_send_enabled() -> bool:
    return os.environ.get("TWILIO_SMS_ENABLED", "false").lower() == "true"


def _safe_sms_body(body: str) -> str:
    lowered = body.lower()
    blocked_terms = (
        "diagnosis",
        "medication dose",
        "credit card",
        "payment method",
        "contract",
        "minor",
        "ssn",
        "social security",
    )
    if any(term in lowered for term in blocked_terms):
        raise HTTPException(400, "SMS body contains blocked sensitive-detail terms")
    if "reply stop" not in lowered or "help" not in lowered:
        raise HTTPException(400, "SMS body must include STOP and HELP instructions")
    if not body.startswith("EquineSync:"):
        raise HTTPException(400, "SMS body must start with EquineSync brand name")
    return body


def _rule_matches(rules: Optional[dict], event_type: str, category: Optional[str]) -> bool:
    if not rules:
        return False
    cats = rules.get(event_type)
    if cats is None:
        return False
    if cats == "*" or "*" in cats:
        return True
    return bool(category and category in cats)


def _storable_rules(rules):
    """Rules with every category set as a sorted list (what Mongo stores and
    ``_rule_matches`` reads equally)."""
    if not isinstance(rules, dict):
        return rules
    return {event: sorted(cats) if isinstance(cats, (set, frozenset)) else cats for event, cats in rules.items()}


def _default_prefs(user_id: str) -> dict:
    return {
        "user_id": user_id,
        "inbox_enabled": True,
        "email_enabled": True,
        "push_enabled": False,
        "sms_enabled": False,
        "sms_phone_number": None,
        "sms_phone_hash": None,
        "sms_consent_status": "not_opted_in",
        "sms_consent_source": None,
        "sms_consent_language": SMS_CONSENT_LANGUAGE,
        "digest_enabled": True,
        # Copies, with sets as sorted lists: Mongo can store them, JSON gets a stable order, and no caller
        # shares the module's rules.
        "inbox_rules": _storable_rules(copy.deepcopy(DEFAULT_INBOX_RULES)),
        "email_rules": _storable_rules(copy.deepcopy(DEFAULT_EMAIL_RULES)),
    }


async def _get_user_prefs(db, user_id: str) -> dict:
    rec = await db.notification_preferences.find_one({"user_id": user_id}, {"_id": 0})
    defaults = _default_prefs(user_id)
    if rec:
        # Merge in any new defaults that were added after this row was first saved.
        for k, v in defaults.items():
            rec.setdefault(k, v)
        return rec
    return defaults


# ---------- channel handlers ----------

# FF-29-R004 / FF-29-R011, dormant behind COMMS_FEATURES=dispatch_ledger:
# each delivery has a stable identity (event, recipient, channel), so a
# retried event cannot repeat a recipient, and each channel's outcome is kept
# on its own. The per-event claim above stops two drains working one event at
# once; this stops a drain that sent and then lost its lease (or failed part
# way) from sending again.
DISPATCH_LEDGER = "dispatch_ledger"
DELIVERY_COLLECTION = "notification_deliveries"
EMAIL_ACCEPTED = "accepted"
EMAIL_SENDING = "sending"
EMAIL_FAILED = "failed"
EMAIL_UNKNOWN = "outcome_unknown"
EMAIL_HELD = "held"
EMAIL_NOT_CONFIGURED = "not_configured"
EMAIL_DEFERRED = "deferred"
EMAIL_NOT_SENT = "not_sent"
INBOX_WRITTEN = "written"   # an in-app notice held on one pass and received on a later one
EMAIL_OUTCOMES = (EMAIL_ACCEPTED, EMAIL_FAILED, EMAIL_NOT_CONFIGURED, EMAIL_UNKNOWN)
# The mailer's answer (mailer.send with preserve_ambiguity) in the ledger's words (B30 review, 9 Dec): accepted only
# when the email service took it; a refusal (a 4xx, or a sandbox that may not send to this address) is failed; an
# answer that may have followed acceptance (a timeout, a 5xx, no answer) is outcome_unknown, never sent again; no key
# set up is not_configured. mailer.send reports a provider's errors as its answer, not by raising.
_MAILER_OUTCOMES = {"sent": EMAIL_ACCEPTED, "error": EMAIL_FAILED, "sandbox": EMAIL_FAILED,
                    "unknown": EMAIL_UNKNOWN, "dev_logged": EMAIL_NOT_CONFIGURED}


def _email_outcome(answer: Any) -> str:
    """A mailer that gives no status gives no evidence the email service took the email."""
    status = answer.get("status") if isinstance(answer, dict) else None
    return _MAILER_OUTCOMES.get(status, EMAIL_UNKNOWN)


def _ledger_on() -> bool:
    from core import comms_features
    return comms_features.enabled(DISPATCH_LEDGER)


def _delivery_key(event_id: str, user_id: str, channel: str) -> str:
    raw = f"{event_id}\x1f{user_id}\x1f{channel}"
    return "ntf_" + hashlib.sha256(raw.encode("utf-8")).hexdigest()[:32]


async def _deliver_inbox(db, recipient_user_id: str, event: dict) -> bool:
    """Append to per-user inbox. With the ledger on, the row's id is stable
    per event and recipient and the write is an upsert: a retry finds the row
    it made and adds nothing. Returns whether a row was created."""
    doc = {
        "id": _new_id(),
        "user_id": recipient_user_id,
        "event_id": event["id"],
        "event_type": event.get("event_type"),
        "category": event.get("category"),
        "title": (event.get("payload_snapshot") or {}).get("title") or event.get("event_type"),
        "summary": _summarize(event),
        "task_id": event.get("task_id"),
        "subject_horse_ids": event.get("subject_horse_ids", []),
        "occurred_at": event.get("occurred_at"),
        "read_at": None,
        "created_at": _iso(_now()),
    }
    from core import task_event_scope as scope   # call time: harnesses stub core modules
    if scope.applies(event.get("event_type")):
        # A task's own title is free text naming horses or people: only a reader who may read every horse on the task
        # reads it; anyone else gets the category's words and only their own horses (lead, 15 Nov 2026).
        words = await scope.words_for(db, event, [recipient_user_id])
        doc[scope.SCOPED] = scope.FULL if words["full"] else scope.GENERIC
        if not words["full"]:
            doc.update({"title": words["title"], "summary": _summarize(event, title=words["title"]),
                        "subject_horse_ids": words["horse_ids"]})
    conversation_id = (event.get("payload_snapshot") or {}).get("conversation_id")
    if conversation_id:
        # FF-28-R001: the bell opens this conversation (core/notification_links).
        doc["conversation_id"] = conversation_id
    from core import restock_notices
    if restock_notices.is_restock_event(event.get("event_type")) and event.get("barn_id"):
        # FF-24-R003: the request's barn, so a reader who works there as a second barn reads which barn it is
        # (in_app_notices._named).
        doc["barn_id"] = event["barn_id"]
    if _ledger_on():
        # Keyed by _id (unique by definition), so concurrent upserts cannot
        # both insert; readers project _id away and use the same value as id.
        key = _delivery_key(event["id"], recipient_user_id, "inbox")
        doc["id"] = key
        from core import in_app_notices  # C47: the one in-app notice writer (call time)
        result = await in_app_notices.update_one(db, {"_id": key}, {"$setOnInsert": doc}, upsert=True,
                                                 already_routed=_message_event(event))
        if in_app_notices.outcome(result) == in_app_notices.HELD:
            # FF-29-R011 (B30 review): a minor's notice that no guardian may receive reached nobody. The ledger keeps
            # that per event, as it keeps an email's, so a notice that reached everyone else never hides it.
            from core.minor_communication import HELD_GUARDIAN_UNDELIVERABLE
            await db[DELIVERY_COLLECTION].update_one({"_id": key}, {"$setOnInsert": {
                "event_id": event["id"], "user_id": recipient_user_id, "channel": "inbox", "state": EMAIL_HELD,
                "reason": HELD_GUARDIAN_UNDELIVERABLE, "created_at": _iso(_now())}}, upsert=True)
        else:
            # Someone received it on this pass (a guardian was verified since an earlier pass held it, say): the hold
            # recorded then no longer stands. Only a held record changes.
            await db[DELIVERY_COLLECTION].update_one({"_id": key, "state": EMAIL_HELD}, {"$set": {
                "state": INBOX_WRITTEN, "updated_at": _iso(_now())}})
        return getattr(result, "upserted_id", None) is not None
    from core import in_app_notices  # C47: the one in-app notice writer (call time)
    await in_app_notices.insert_one(db, doc, already_routed=_message_event(event))
    return True


def _message_event(event: dict) -> bool:
    """A message's own notice: its readers are the message's recipients, who already went through the
    recipient rules when it was sent (a minor's guardians are recipients themselves), so it is not routed
    again (founder C47 PR 2)."""
    return str(event.get("event_type") or "").startswith("message.")


def _summarize(event: dict, title: Optional[str] = None) -> str:
    """``title``: the words a reader gets in place of the task's own (core/task_event_scope)."""
    snap = event.get("payload_snapshot") or {}
    title = title or snap.get("title") or event.get("event_type")
    et = event.get("event_type")
    outcome = snap.get("outcome")
    if et == "task.completed":
        # Only a done is "done": a partial or a problem closes the task too, and never reads as done (C58).
        if outcome == "partial":
            return f"{title} partly done"
        if outcome == "issue":
            return f"{title}: problem recorded"
        return f"{title} marked done"
    if et == "task.skipped":
        if outcome == "refused":
            return f"{title} — horse refused"
        return f"{title} skipped"
    if et == "task.voided":
        return f"Completion of {title} reverted"
    if et == "task.created":
        return f"{title} scheduled"
    if et == "task.reassigned":
        return f"{title} reassigned"
    if et == "message.received":
        # FF-28-R001: the subject, never the body.
        return snap.get("subject") or title
    from core import restock_notices   # call time: harnesses stub core modules
    if restock_notices.is_restock_event(et):
        # FF-24-R003: the stored sentence with the reason as written.
        return snap.get("summary") or title
    return title


# Whom an email's words are decided for (core/task_event_scope): set around each _deliver_email call, so that
# function keeps the signature tests replace it with. Unset: the recipient themself.
_EMAIL_SCOPE: "contextvars.ContextVar[Optional[List[str]]]" = contextvars.ContextVar("notification_email_scope", default=None)


async def _deliver_email(db, recipient_user_id: str, event: dict, mailer, to_email: Optional[str] = None) -> str:
    """Send an email digest entry (very lightweight in P1). ``to_email`` is
    the address the delivery-resolution chokepoint returned
    (FD-2026-09-20-03); the account address is used only when no chokepoint
    ran, which the source-scan test forbids for user-addressed sends.
    Returns ``accepted`` (the email service took it), ``failed``,
    ``outcome_unknown`` or ``not_configured`` (_email_outcome); it never
    raises."""
    if mailer is None:
        return EMAIL_NOT_CONFIGURED
    user = await db.users.find_one({"id": recipient_user_id}, {"_id": 0, "email": 1, "full_name": 1})
    if not user:
        return EMAIL_FAILED
    try:
        summary = _summarize(event)
        from core import task_event_scope as scope   # call time: harnesses stub core modules
        if scope.applies(event.get("event_type")):
            # As in the bell: a guardian's copy reads as the young person it stands for (``scope_user_ids``).
            stands_for = _EMAIL_SCOPE.get()   # [] is a copy that stands for no one: the generic words
            words = await scope.words_for(db, event, stands_for if stands_for is not None else [recipient_user_id])
            if not words["full"]:
                summary = _summarize(event, title=words["title"])
        from core import restock_notices
        restock = restock_notices.is_restock_event(event.get("event_type"))
        if restock:
            # FF-24-R003: a guardian's copy says whose request it was ("For {first name}: "), as their bell copy does.
            summary = await restock_notices.for_guardian(db, summary, _EMAIL_SCOPE.get(), recipient_user_id)
        subject = f"EquineSync · {summary}"
        # FF-24-R003: a restock notice carries a reason someone typed; in the email it reads as text.
        shown = html.escape(summary, quote=False) if restock else summary
        body_text = f"Hi {user.get('full_name','there')},\n\n{summary}\n\n— EquineSync"
        body_html = email_look.message(
            f"<p>Hi {user.get('full_name','there')},</p>"
            f"<p>{shown}</p>"
            f"<p>— {email_look.WORDMARK}</p>"
        )
        from core import document_handoff_notices as handoff_notices
        if handoff_notices.is_handoff_event(event.get("event_type")):
            # FF-26-R006: the handoff's own words, as its bell says them, the provider's escaped in the HTML.
            subject, body_text, body_html = handoff_notices.email_words(event.get("payload_snapshot") or {})
        # Use the existing render+send pipeline; fall back to plain text body.
        # mailer.send is a coroutine function; until 20 Sep 2026 this call was
        # never awaited, so no dispatcher email had ever left (Directive 19
        # finding). Await whatever the configured mailer returns.
        result = mailer["send"](
            to=to_email or user["email"],
            subject=subject,
            html=body_html,
            text=body_text,
            # With the ledger on, a possibly-accepted failure is kept apart from a refusal (_email_outcome); with it
            # off the outcome is not kept, so the mailer is called exactly as it was before (no new argument).
            **({"preserve_ambiguity": True} if _ledger_on() else {}),
        )
        if inspect.isawaitable(result):
            result = await result
    except Exception:
        logger.exception("notification email failed for user=%s", recipient_user_id)
        return EMAIL_FAILED
    return _email_outcome(result)


def _scoped_deliveries(resolution: dict) -> List[dict]:
    """Each email delivery with whom its words are decided for (core/task_event_scope): the recipient, or for a
    guardian's copy the young people it stands for. A copy whose young person is not found reads as for no one, so
    it gets the generic words."""
    stands_for: Dict[str, List[str]] = {}
    for applied in (resolution.get("policy") or {}).get("applied") or []:
        for guardian in (applied.get("guardian_copies") or []):   # only a guardian who got a copy for them
            stands_for.setdefault(guardian, []).append(applied.get("user_id"))
    from core.minor_communication import AS_RECIPIENT
    return [{**d, "scope_user_ids": [d["user_id"]] if d.get("as", AS_RECIPIENT) == AS_RECIPIENT
             else [u for u in stands_for.get(d["user_id"], []) if u]}
            for d in resolution.get("deliveries") or []]


async def _ledgered_email(db, event: dict, delivery: dict, mailer, evidence: Optional[dict] = None) -> str:
    """One email under the delivery ledger. An email already accepted is not
    sent again; one whose earlier attempt never recorded an outcome (a crash
    or lost lease after handing it to the mailer) is marked outcome_unknown
    and not sent again either, so a retry never repeats a recipient. That is
    at-most-once: a crash after taking "sending" and before the mailer call
    loses that email, and the record says outcome_unknown.

    Each attempt carries its own token and records its outcome against that
    token, so an attempt that outlived its lease still records what really
    happened even if another drain marked the record unknown meanwhile."""
    from pymongo.errors import DuplicateKeyError
    key = _delivery_key(event["id"], delivery["user_id"], "email")
    now = _iso(_now())
    # Read the recipient before taking the delivery: a lookup error here
    # leaves nothing marked "sending", so the event's retry can send it.
    if not await db.users.find_one({"id": delivery["user_id"]}, {"_id": 0, "id": 1}):
        return EMAIL_FAILED
    existing = await db[DELIVERY_COLLECTION].find_one({"_id": key}, {"_id": 0, "state": 1})
    state = (existing or {}).get("state")
    if state in (EMAIL_ACCEPTED, EMAIL_UNKNOWN):
        return state
    if state == EMAIL_SENDING:
        await db[DELIVERY_COLLECTION].update_one(
            {"_id": key, "state": EMAIL_SENDING}, {"$set": {"state": EMAIL_UNKNOWN, "updated_at": now}})
        return EMAIL_UNKNOWN
    token = _new_id()
    try:
        taken = await db[DELIVERY_COLLECTION].update_one(
            {"_id": key, "state": {"$nin": [EMAIL_ACCEPTED, EMAIL_SENDING, EMAIL_UNKNOWN]}},
            {"$set": {"state": EMAIL_SENDING, "attempt_token": token, "updated_at": now, **(evidence or {})},
             "$setOnInsert": {"event_id": event["id"], "user_id": delivery["user_id"], "channel": "email",
                              "delivery_kind": delivery.get("kind"), "created_at": now},
             "$inc": {"attempts": 1}},
            upsert=True)
    except DuplicateKeyError:
        return EMAIL_UNKNOWN  # another writer holds this delivery
    if getattr(taken, "matched_count", 0) == 0 and getattr(taken, "upserted_id", None) is None:
        return EMAIL_UNKNOWN
    try:
        scope_token = _EMAIL_SCOPE.set(delivery.get("scope_user_ids"))   # not ``token``: that is the attempt's
        try:
            outcome = await _deliver_email(db, delivery["user_id"], event, mailer, to_email=delivery["address"])
        finally:
            _EMAIL_SCOPE.reset(scope_token)
    except Exception:
        # _deliver_email catches the mailer's own errors, so whatever escapes
        # came before anything was handed over: record a failure, which the
        # event's retry may send again.
        try:
            await db[DELIVERY_COLLECTION].update_one(
                {"_id": key, "attempt_token": token}, {"$set": {"state": EMAIL_FAILED, "updated_at": _iso(_now())}})
        except Exception:
            logger.exception("could not record a failed delivery for event=%s", event.get("id"))
        raise
    if outcome not in EMAIL_OUTCOMES:
        outcome = EMAIL_FAILED
    await db[DELIVERY_COLLECTION].update_one(
        {"_id": key, "attempt_token": token}, {"$set": {"state": outcome, "updated_at": _iso(_now())}})
    return outcome


async def _defer_email(db, event: dict, delivery: dict, settings: dict, until) -> bool:
    """Record that this recipient's email waits for their quiet hours to end
    (FF-29-R002). Returns False when the email already went (or its outcome
    is unknown), so a deferral never replaces a send."""
    from core import recipient_quiet_hours as rqh
    key = _delivery_key(event["id"], delivery["user_id"], "email")
    now = _iso(_now())
    record = {"state": EMAIL_DEFERRED, "reason": "quiet_hours", "window": rqh.window_record(settings, until),
              "classification": (event.get("payload_snapshot") or {}).get("priority") or "routine", "updated_at": now}
    from pymongo.errors import DuplicateKeyError
    try:
        result = await db[DELIVERY_COLLECTION].update_one(
            {"_id": key, "state": {"$nin": [EMAIL_ACCEPTED, EMAIL_SENDING, EMAIL_UNKNOWN]}},
            {"$set": record, "$setOnInsert": {"event_id": event["id"], "user_id": delivery["user_id"], "channel": "email",
                                             "delivery_kind": delivery.get("kind"), "created_at": now}},
            upsert=True)
    except DuplicateKeyError:
        return False
    return bool(getattr(result, "matched_count", 0) or getattr(result, "upserted_id", None))


async def _close_stale_deferrals(db, event_id: str, still_resolved: set) -> None:
    """A recipient deferred on an earlier pass who is no longer resolved for
    this email (email turned off, account ended, guardian changed) is not
    sent it; their record says so instead of waiting forever."""
    await db[DELIVERY_COLLECTION].update_many(
        {"event_id": event_id, "channel": "email", "state": EMAIL_DEFERRED, "user_id": {"$nin": sorted(still_resolved)}},
        {"$set": {"state": EMAIL_NOT_SENT, "closed_reason": "no_longer_a_recipient", "updated_at": _iso(_now())}})


# ---------- core dispatch ----------

async def _candidate_recipients(db, event: dict) -> list[str]:
    """Resolve who should receive an event.

    Phase 1 single-tenant heuristics:
    - The actor (if present) gets no self-notification.
    - Same-barn non-actor admins/barn_managers receive inbox events by default.
    - Horse owners receive curated events only (filtered by category match).
    - FF-04-R009: only current principals. Recipients are resolved again
      when a held email is released, so an account ended or suspended during
      the hold gets no pending send.
    """
    actor = event.get("actor_user_id")
    # task_engine.DEFAULT_TENANT_ID ("default") is stamped on every writer's events; it isn't a barn.
    tenant = event.get("tenant_id")
    barn_id = event.get("barn_id") or (tenant if tenant != "default" else None)
    from core import owner_update_email as oue
    if event.get("event_type") == oue.EVENT_TYPE:
        # FF-29-R009: an owner update names its audience (who reads it in the
        # app); it reaches exactly those people, current principals only.
        # Recomputed now: an update archived, or a horse whose owners changed,
        # since publishing reaches only those who can still read it.
        # (current_audience counts current principals only.)
        still = set(await oue.current_audience(db, event))
        return sorted({str(x) for x in (event.get("recipient_user_ids") or []) if x and str(x) in still} - {actor})
    if event.get("event_type") == "message.received":
        # FF-28-R001: those who could read the message when it was sent and
        # still can (the read paths are asked again), never its sender.
        from core import message_notices
        still = set(await message_notices.current_readers(db, event))
        return sorted({str(x) for x in (event.get("recipient_user_ids") or []) if x and str(x) in still} - {actor})
    from core import restock_notices
    if restock_notices.is_restock_event(event.get("event_type")):
        # FF-24-R003: the person the event names, while still the request's requester or someone whose request is
        # combined into it, and a member of that barn who may raise requests; never the person who made the decision.
        return sorted(set(await restock_notices.current_recipients(db, event)) - {actor})
    from core import document_handoff_notices as handoff_notices
    if handoff_notices.is_handoff_event(event.get("event_type")):
        # FF-26-R006: the people the handoff names whom its read path still admits (asked again when an email that
        # waited for quiet hours is sent), never the provider who sent it.
        return sorted(set(await handoff_notices.current_readers(db, event)) - {actor})
    if not barn_id:
        # No barn, no audience: without one the queries below would reach admins and owners of every barn.
        # The count shows whether any writer sends such events (3 Nov 2026).
        global _no_barn_events
        _no_barn_events += 1
        logger.warning("task event %s (%s) names no barn or tenant, so nobody was told; %d this process",
                       event.get("id"), event.get("event_type"), _no_barn_events)
        return []
    recipients = set()
    # Staff/admins
    staff = await db.users.find(
        {"role": {"$in": ["admin", "barn_manager"]}, "barn_id": barn_id}, PRINCIPAL_STATUS_PROJECTION,
    ).to_list(100)
    for u in staff:
        if principal_is_current(u):
            recipients.add(u["id"])
    # Horse owners whose horses are subjects of this event — curated categories only
    subjects = event.get("subject_horse_ids") or []
    if subjects and event.get("category") in {"medication", "farrier", "vet", "rehab", "feed"}:
        from core.barn_members import ANY_ROLE, members  # call time: harnesses stub core modules
        from core.horse_documents import owner_user_ids
        from core.leasee_grants import OWNER_FIELDS, OWNER_LIST_FIELDS
        horses = await db.horses.find(
            {"id": {"$in": subjects}, "barn_id": barn_id},
            {"_id": 0, **{field: 1 for field in (*OWNER_FIELDS, *OWNER_LIST_FIELDS)}},
        ).to_list(200)
        owner_ids = sorted({uid for h in horses for uid in owner_user_ids(h)})
        if owner_ids:
            # Directive 19 finding F-19-2: ownership is the horse's owner_id, not
            # the user's role. A login issued from a student profile is role
            # "rider" and a minor who owns a horse never became a candidate, so
            # the guardian-copy path for owner notices was unreachable. Any
            # current member of this barn the horse names as owner is a
            # candidate, co-owners included (founder C91); the delivery
            # chokepoint decides what a minor owner may receive.
            recipients.update(await members(db, barn_id, ANY_ROLE, only=owner_ids))
    recipients.discard(actor)
    return list(recipients)


async def _roles_in_other_barns(db, user: dict, items: list) -> dict:
    """{barn id: the reader's role there} for rows from a barn they aren't working in: a row's link is for the page
    it opens in its own barn, and the bell switches to that barn first. A failed read leaves the links as they were."""
    if not any(n.get("barn_id") and n["barn_id"] != user.get("barn_id") for n in items):
        return {}
    try:
        from core.active_barn import barns_for
        return {b["barn_id"]: b["role"] for b in await barns_for(db, user)
                if b.get("barn_id") != user.get("barn_id") and b.get("role")}
    except Exception:
        logger.exception("the reader's roles in their other barns could not be read")
        return {}


async def _with_links(db, user: dict, items: list) -> list:
    """Each row with the page it opens, for the role held in the row's own barn."""
    from core.notification_links import with_link
    roles = await _roles_in_other_barns(db, user, items)
    return [with_link(n, {**user, "role": roles[n["barn_id"]]} if n.get("barn_id") in roles else user) for n in items]


async def _quiet_hold(db, event: dict) -> Optional[str]:
    """G1 WS-E (ES-FEAT-TASKS-011): during the barn's quiet hours a
    non-critical event's email is held until they end. Returns the ISO
    instant to hold until, or None to send now."""
    from core.barn_clock import barn_settings, quiet_hours_state
    if (event.get("payload_snapshot") or {}).get("priority") == "critical":
        return None
    state = quiet_hours_state(await barn_settings(db, event.get("barn_id")))
    return _iso(state["until"]) if state.get("active") and state.get("until") else None


async def _dispatch_event(db, event: dict, mailer):
    recipients = await _candidate_recipients(db, event)
    channels_used = list(event.get("dispatched_channels") or []) if event.get("inbox_delivered_at") else []
    email_wanted: list[str] = []
    for uid in recipients:
        prefs = await _get_user_prefs(db, uid)
        cat = event.get("category")
        et = event.get("event_type")
        inbox_ok = prefs.get("inbox_enabled") and _rule_matches(
            prefs.get("inbox_rules"), et, cat,
        )
        email_ok = prefs.get("email_enabled") and _rule_matches(
            prefs.get("email_rules"), et, cat,
        )
        if et == "message.received":
            # FF-28-R001: the bell only, on by default; a reader's own rule for
            # this event type, if they have one, still decides. Never emailed.
            rules = prefs.get("inbox_rules") or {}
            inbox_ok = bool(prefs.get("inbox_enabled")) and (et not in rules or _rule_matches(rules, et, cat))
            email_ok = False
        from core import restock_notices
        if restock_notices.is_restock_event(et):
            # FF-24-R003: the bell and an email, on by default (stored settings predate this event type); a
            # person's own rule for it, if they have one, still decides, and email_enabled off means no email.
            inbox_rules, email_rules = prefs.get("inbox_rules") or {}, prefs.get("email_rules") or {}
            inbox_ok = bool(prefs.get("inbox_enabled")) and (et not in inbox_rules or _rule_matches(inbox_rules, et, cat))
            email_ok = bool(prefs.get("email_enabled")) and (et not in email_rules or _rule_matches(email_rules, et, cat))
        from core import document_handoff_notices as handoff_notices
        if handoff_notices.is_handoff_event(et):
            # FF-26-R006: core/document_handoff_notices writes the bell itself, at once, so none here. The email is on
            # by default (stored settings predate this event type); a person's own rule for it, if they have one, still
            # decides, and email_enabled off means no email.
            email_rules = prefs.get("email_rules") or {}
            inbox_ok = False
            email_ok = bool(prefs.get("email_enabled")) and (
                et not in email_rules or _rule_matches(email_rules, et, cat))
        if et == "owner_update.published":
            # FF-29-R009: the owner's cadence decides, not the category rules.
            from core import owner_update_email as oue
            email_ok = bool(prefs.get("email_enabled")) and oue.enabled() and oue.wants_each_email(prefs, event)
            if email_ok:
                # Noted before sending, so the daily digest never repeats it; a reader
                # the digest already took over (while the event was held) is not emailed.
                noted = await db.task_events.update_one({"id": event["id"], oue.DIGEST_CLAIMED: {"$ne": uid}},
                                                        {"$addToSet": {oue.EACH_EMAILED: uid}})
                email_ok = bool(noted.matched_count)
            elif uid in (event.get(oue.EACH_EMAILED) or []) and \
                    not await oue.each_email_taken(db, event["id"], uid, event.get("barn_id")):
                # A later pass (after a hold) no longer emails this reader and none was taken.
                await db.task_events.update_one({"id": event["id"]}, {"$pull": {oue.EACH_EMAILED: uid}})
        delivered_now = False
        if inbox_ok and not event.get("inbox_delivered_at"):
            if restock_notices.is_restock_event(et) and await restock_notices.bell_restricted(db, event, uid):
                # FF-24-R003: a guardian's contact restriction on the person who decided holds the bell as it holds
                # the email (resolve_delivery_recipients, below); the ledger keeps why, as it does for the email.
                if _ledger_on():
                    from core.minor_communication import HELD_CONTACT_RESTRICTION
                    await db[DELIVERY_COLLECTION].update_one(
                        {"_id": _delivery_key(event["id"], uid, "inbox")}, {"$setOnInsert": {
                            "event_id": event["id"], "user_id": uid, "channel": "inbox", "state": EMAIL_HELD,
                            "reason": HELD_CONTACT_RESTRICTION, "created_at": _iso(_now())}}, upsert=True)
            else:
                from core import in_app_notices
                # The decider is no one's guardian copy (restock_notices.decider names them only for a restock event).
                with in_app_notices.told_already(restock_notices.decider(event)):
                    await _deliver_inbox(db, uid, event)
                channels_used.append("inbox")
                delivered_now = True
        if et == "message.received" and (delivered_now or not inbox_ok):
            # FF-28-R009: "notified" only for a bell written in this pass, "turned
            # off" only when their settings said so (a re-dispatch after the bells
            # went out records nothing), and never allowed to stop other readers'.
            try:
                from core import message_outcomes
                await message_outcomes.record_notice(db, (event.get("payload_snapshot") or {}).get("message_id"), uid, delivered_now)
            except Exception:
                logger.exception("message notice outcome not recorded for event=%s", event.get("id"))
        if email_ok:
            email_wanted.append(uid)
    from core import recipient_quiet_hours as rqh
    per_recipient_quiet = rqh.enabled()
    if email_wanted and not per_recipient_quiet:
        hold_until = await _quiet_hold(db, event)
        if hold_until:
            # the inbox went out; the email waits for morning
            await db.task_events.update_one({"id": event["id"]}, {"$set": {
                "inbox_delivered_at": _iso(_now()), "dispatched_channels": list(set(channels_used)),
                "hold_until": hold_until, "held_channels": ["email"], "recipient_count": len(recipients)},
                "$unset": {"dispatch_claim": ""}})
            return
    delivery_policy = None
    channel_outcomes = None
    delivered_to: list = []
    if email_wanted:
        # FD-2026-09-20-03: every email with a user-addressed recipient goes
        # through the delivery-resolution chokepoint. A task event summary is a
        # schedule or system notice on the founder's allowlist, so with C47 off
        # a 13 to 17 recipient receives it without a guardian copy (with C47 on
        # it copies them; an owner update always does, see below); an under-13
        # or unknown-age recipient is replaced by their guardians; a restricted
        # adult-minor pair is held.
        from core.minor_communication import resolve_delivery_recipients
        actor = None
        if event.get("actor_user_id"):
            actor = await db.users.find_one({"id": event["actor_user_id"]}, {"_id": 0, "id": 1, "barn_id": 1,
                                                                             "role": 1, "minor_status": 1})
        from core import document_handoff_notices as handoff_notices, restock_notices
        if restock_notices.is_restock_event(event.get("event_type")):
            # FF-24-R003: words a manager wrote to the requester, not a schedule or system notice on the
            # allowlist, so the minor rules apply in full (a 13 to 17 requester's guardians are copied).
            resolution = await resolve_delivery_recipients(
                db, channel="email", recipient_user_ids=email_wanted,
                source={"kind": "task_event", "id": event.get("id")},
                template=restock_notices.EMAIL_TEMPLATE, actor_user=restock_notices.at_request_barn(actor, event),
                already_told=restock_notices.decider(event),   # the decider is no one's guardian copy
            )
        elif handoff_notices.is_handoff_event(event.get("event_type")):
            # FF-26-R006: asked as the handoff asked it, the provider as the sender in the barn the handoff was made
            # in (the email switch was read above, as for every event).
            resolution = await resolve_delivery_recipients(
                db, channel="email", recipient_user_ids=email_wanted,
                source={"kind": "document_handoff", "id": (event.get("payload_snapshot") or {}).get("handoff_id")},
                actor_user=handoff_notices.actor_at_barn(actor, event),
            )
        elif event.get("event_type") == "owner_update.published":
            # FF-29-R009: an owner update is not a schedule or system notice,
            # so it is not on the founder's allowlist: the minor rules apply in
            # full (a 13 to 17 owner's guardians are copied).
            resolution = await resolve_delivery_recipients(
                db, channel="email", recipient_user_ids=email_wanted,
                source={"kind": "task_event", "id": event.get("id")},
                template="owner_update_notice", actor_user=actor,
            )
        else:
            resolution = await resolve_delivery_recipients(
                db, channel="email", recipient_user_ids=email_wanted,
                source={"kind": "task_event", "id": event.get("id")},
                template="task_event_notice", actor_user=actor,
            )
        if _ledger_on():
            # FF-29-R011: each channel's outcome stands on its own; an inbox
            # row never certifies an email, and a held recipient is recorded.
            email_outcomes: dict = {}
            critical = (event.get("payload_snapshot") or {}).get("priority") == "critical"
            deferred_until: list = []
            delivered_to = [d["user_id"] for d in resolution["deliveries"]]
            barn = None
            for delivery in _scoped_deliveries(resolution):
                evidence = None
                if per_recipient_quiet:
                    # FF-29-R002: this recipient's own quiet hours (or the barn's).
                    if barn is None:
                        from core.barn_clock import barn_settings
                        barn = await barn_settings(db, event.get("barn_id"))
                    settings = await rqh.windows_for(db, delivery["user_id"], event.get("barn_id"),
                                                     prefs=await _get_user_prefs(db, delivery["user_id"]), barn=barn)
                    until = rqh.hold_until(settings, _now())
                    if until and not critical and await _defer_email(db, event, delivery, settings, until):
                        deferred_until.append(_iso(until))
                        email_outcomes[EMAIL_DEFERRED] = email_outcomes.get(EMAIL_DEFERRED, 0) + 1
                        continue
                    # Recorded in the same write that takes the delivery.
                    evidence = {"classification": "critical" if critical else "routine",
                                "quiet_hours": ("bypassed_critical" if critical else "inside_window_not_deferred") if until
                                else "outside_window"}
                outcome = await _ledgered_email(db, event, delivery, mailer, evidence)
                email_outcomes[outcome] = email_outcomes.get(outcome, 0) + 1
                if outcome == EMAIL_ACCEPTED:
                    channels_used.append("email")
            for held in resolution.get("held") or []:
                key = _delivery_key(event["id"], str(held.get("user_id")), "email")
                if per_recipient_quiet:
                    # Deferred earlier and now held: the record says held, and why.
                    await db[DELIVERY_COLLECTION].update_one({"_id": key, "state": EMAIL_DEFERRED}, {"$set": {
                        "state": EMAIL_HELD, "reason": held.get("reason"), "updated_at": _iso(_now())}})
                await db[DELIVERY_COLLECTION].update_one({"_id": key}, {"$setOnInsert": {
                    "event_id": event["id"], "user_id": held.get("user_id"), "channel": "email",
                    "state": EMAIL_HELD, "reason": held.get("reason"), "created_at": _iso(_now())}}, upsert=True)
                email_outcomes[EMAIL_HELD] = email_outcomes.get(EMAIL_HELD, 0) + 1
            channel_outcomes = {"email": email_outcomes}
            if deferred_until:
                # The others went now; this event comes back when the first
                # deferred recipient's quiet hours end, and the ledger skips
                # everyone already sent.
                await db.task_events.update_one({"id": event["id"]}, {"$set": {
                    "inbox_delivered_at": event.get("inbox_delivered_at") or _iso(_now()),
                    "dispatched_channels": list(set(channels_used)), "hold_until": min(deferred_until),
                    "held_channels": ["email"], "recipient_count": len(recipients),
                    "channel_outcomes": channel_outcomes, "delivery_recipient_policy": resolution["policy"],
                    # A pass that got this far succeeded; earlier errors do not
                    # count against the passes still to come.
                    "dispatch_attempts": 0},
                    "$unset": {"dispatch_claim": ""}})
                await _close_stale_deferrals(db, event["id"], {d["user_id"] for d in resolution["deliveries"]})
                return
        else:
            for delivery in _scoped_deliveries(resolution):
                scope_token = _EMAIL_SCOPE.set(delivery["scope_user_ids"])
                try:
                    await _deliver_email(db, delivery["user_id"], event, mailer, to_email=delivery["address"])
                finally:
                    _EMAIL_SCOPE.reset(scope_token)
                channels_used.append("email")
        delivery_policy = resolution["policy"]
    if per_recipient_quiet:
        await _close_stale_deferrals(db, event["id"], set(delivered_to))
    update = {
        "dispatched_at": _iso(_now()),
        "dispatched_channels": list(set(channels_used)),
        "recipient_count": len(recipients),
    }
    if event.get("hold_until"):
        update["held_until"] = event["hold_until"]
        update["hold_until"] = None
    if delivery_policy is not None:
        update["delivery_recipient_policy"] = delivery_policy
    if channel_outcomes is not None:
        update["channel_outcomes"] = channel_outcomes
    await db.task_events.update_one({"id": event["id"]}, {"$set": update, "$unset": {"dispatch_claim": ""}})


def _due_filter(now_iso: str) -> dict:
    return {"dispatched_at": {"$exists": False},
            "$or": [{"hold_until": {"$exists": False}}, {"hold_until": None}, {"hold_until": {"$lte": now_iso}}]}


async def _claim(db, event_id: str) -> Optional[dict]:
    """Atomically take one due event for this pass, or None when another
    drain holds it (or already sent it). Returns the event as claimed."""
    now = _now()
    return await db.task_events.find_one_and_update(
        {"$and": [{"id": event_id}, _due_filter(_iso(now)),
                  {"$or": [{"dispatch_claim": {"$exists": False}}, {"dispatch_claim.until": {"$lte": _iso(now)}}]}]},
        {"$set": {"dispatch_claim": {"token": _new_id(), "until": _iso(now + timedelta(seconds=CLAIM_LEASE_SECONDS))}}},
        projection={"_id": 0}, return_document=ReturnDocument.AFTER,
    )


async def dispatch_claimed(db, ev: dict, mailer=None) -> None:
    """Dispatch one event this caller has claimed (_claim). Transient-error
    tolerance (Batch C, Feb 2026): an event that raises is retried up to
    MAX_DISPATCH_ATTEMPTS times across polling cycles; only after the cap is it
    marked dispatched-with-error, so a momentary DB hiccup or email-provider
    blip no longer permanently drops an in-app notification."""
    try:
        await _dispatch_event(db, ev, mailer)
    except Exception:
        attempts = int(ev.get("dispatch_attempts") or 0) + 1
        logger.exception(
            "Notification dispatch failed for event=%s (attempt %d/%d)",
            ev.get("id"), attempts, MAX_DISPATCH_ATTEMPTS,
        )
        if attempts >= MAX_DISPATCH_ATTEMPTS:
            # Cap reached — finalise so we don't loop forever. An email
            # still waiting for quiet hours will not be sent; say so. Email
            # only: a phone push for the event's notice has its own outcome
            # (core/phone_notifications, FF-29-R011).
            await db[DELIVERY_COLLECTION].update_many(
                {"event_id": ev["id"], "channel": "email", "state": EMAIL_DEFERRED},
                {"$set": {"state": EMAIL_NOT_SENT, "closed_reason": "dispatch_failed", "updated_at": _iso(_now())}})
            await db.task_events.update_one(
                {"id": ev["id"]},
                {"$set": {
                    "dispatched_at": _iso(_now()),
                    "dispatched_channels": ["error"],
                    "dispatch_attempts": attempts,
                }, "$unset": {"dispatch_claim": ""}},
            )
        else:
            # Leave dispatched_at unset so the next poll picks it up again.
            await db.task_events.update_one(
                {"id": ev["id"]},
                {"$set": {
                    "dispatch_attempts": attempts,
                    "last_attempt_at": _iso(_now()),
                }, "$unset": {"dispatch_claim": ""}},
            )


async def dispatch_now(db, event_id: str, mailer=None) -> bool:
    """Dispatch one event in the caller's own request, as a drain pass would,
    so its effects exist when the caller returns rather than arriving later.
    When a pass already holds it, wait for that pass, and take over if it lets
    go without sending. True once it was dispatched, here or by that pass, or
    tried here (a failure is left to the drain's retries). False when it can't
    be: it doesn't exist, it is held until later, or the pass holding it is
    still at it after DISPATCH_WAIT_SECONDS, when it arrives late."""
    deadline = asyncio.get_running_loop().time() + DISPATCH_WAIT_SECONDS
    while True:
        ev = await _claim(db, event_id)
        if ev is not None:
            await dispatch_claimed(db, ev, mailer)
            return True
        row = await db.task_events.find_one({"id": event_id}, {"_id": 0, "dispatched_at": 1, "hold_until": 1})
        if row is None:
            return False
        if row.get("dispatched_at"):
            return True
        if row.get("hold_until") and row["hold_until"] > _iso(_now()):
            return False
        if asyncio.get_running_loop().time() >= deadline:
            logger.warning("Notification event=%s still held by another pass after %ss", event_id, DISPATCH_WAIT_SECONDS)
            return False
        await asyncio.sleep(DISPATCH_WAIT_STEP_SECONDS)


async def drain_once(db, mailer=None) -> int:
    """One pass: dispatch up to BATCH_SIZE undispatched events this pass claims.
    Returns how many it claimed (each through dispatch_claimed, with its retries).
    """
    cursor = db.task_events.find(_due_filter(_iso(_now())), {"_id": 0}).sort("occurred_at", 1).limit(BATCH_SIZE)
    events = await cursor.to_list(BATCH_SIZE)
    claimed = 0
    for listed in events:
        ev = await _claim(db, listed["id"])
        if ev is None:
            continue
        claimed += 1
        await dispatch_claimed(db, ev, mailer)
    return claimed


async def _phone_pass(db) -> None:
    """Phone notifications PR 1 (COMMS_FEATURES=phone_notifications): one pass of the phone sender. It runs in a loop
    of its own (_phone_loop), so a slow or stuck email drain never holds a safety push back; a failure in it is
    logged and the loop goes on."""
    from core import phone_notifications as phone   # call time: harnesses stub core modules
    if not phone.enabled():
        return
    try:
        await phone.send_pass(db)
    except Exception:
        logger.exception("Phone notification pass failed")


def _loop_interval(poll_seconds: float) -> float:
    """The phone loop's wait between passes: NOTIFY_POLL_SECONDS (10 by default), and never more than a minute while
    the phone sender is on (its safety pushes go on the next pass at any hour)."""
    from core import phone_notifications as phone
    return phone.pass_interval_seconds(poll_seconds) if phone.enabled() else poll_seconds


async def _phone_loop(db, sleep, poll_seconds: float) -> None:
    """The phone sender's own loop beside the email drain. With the switch off each round does nothing."""
    while True:
        await _phone_pass(db)
        await sleep(_loop_interval(poll_seconds))


async def start_dispatcher(db, mailer=None, *, sleep=None, poll_seconds=None):
    """Background loop. Cancelable via task cancellation.

    ``ensure_indexes`` is best-effort here, matching the fail-open posture
    used for index creation everywhere else in the app: a transient Mongo
    blip (or an index-option conflict) at boot must not prevent the poll
    loop below from ever starting. Without this try/except, an exception
    here raised out of the coroutine before ``while True`` was ever
    reached, permanently killing the dispatcher task with no restart and
    no alert -- notifications just silently stopped.

    ``sleep`` and ``poll_seconds`` exist for tests; production passes neither.
    """
    try:
        await ensure_indexes(db)
    except Exception:
        logger.exception("Could not create notification indexes; dispatcher starting anyway")
    sleep = sleep or asyncio.sleep
    poll = POLL_INTERVAL_SECONDS if poll_seconds is None else poll_seconds
    await sleep(8)  # let server settle after startup
    # Phone notifications PR 1: the phone pass keeps its own time (at most a minute apart), whatever the drain does.
    phone_loop = asyncio.create_task(_phone_loop(db, sleep, poll))
    try:
        while True:
            try:
                n = await drain_once(db, mailer)
                if n:
                    logger.info("Notifications: dispatched %d events", n)
            except Exception:
                logger.exception("Notification loop failed")
            await sleep(poll)
    finally:
        # Cancelled (or stopped for any reason): the phone loop stops with it; the supervisor starts both again.
        phone_loop.cancel()
        try:
            await phone_loop
        except (asyncio.CancelledError, Exception):   # its cancellation, or how it ended: the dispatcher's stands
            pass


NOTIFICATION_ID_INDEX = "notifications_id_unique"


async def ensure_notification_id_index(db) -> None:
    """notifications.id is unique, so a notice written once by a fixed id (an upsert on {"id": ...}) is one row even
    when two requests write it at the same moment: MongoDB retries the second upsert as an update. Raises if rows
    already share an id; startup runs it as a block of its own (core/lifespan.py, "notification_ids"), so that failure
    is reported on /api/health/ready and stops nothing else. Kept beside ensure_indexes, which builds the collection's
    other two indexes."""
    await db.notifications.create_index([("id", 1)], unique=True, name=NOTIFICATION_ID_INDEX)


async def ensure_indexes(db):
    await db.notifications.create_index([("user_id", 1), ("created_at", -1)])
    await db.notifications.create_index([("user_id", 1), ("read_at", 1)])
    # FF-28-R009: a message's recipient outcomes are read by message (core/message_outcomes).
    await db["message_recipient_outcomes"].create_index([("message_id", 1)])
    await db.notification_preferences.create_index([("user_id", 1)], unique=True)
    await db[PUSH_TOKEN_COLLECTION].create_index(
        [("user_id", 1), ("token_hash", 1)],
        unique=True,
    )
    await db[PUSH_TOKEN_COLLECTION].create_index([("user_id", 1), ("enabled", 1), ("updated_at", -1)])
    # A registration disables other people's enabled rows for the same device token.
    await db[PUSH_TOKEN_COLLECTION].create_index([("token_hash", 1), ("enabled", 1)])
    await db[PUSH_SEND_COLLECTION].create_index([("user_id", 1), ("created_at", -1)])
    await db.sms_consent_records.create_index([("user_id", 1), ("created_at", -1)])
    await db.sms_consent_records.create_index([("phone_hash", 1), ("created_at", -1)])
    await db.sms_delivery_events.create_index([("message_sid", 1), ("created_at", -1)])
    await db.sms_delivery_events.create_index([("phone_hash", 1), ("created_at", -1)])
    # B30: barn management's delivery ledger (core/delivery_ledger_view) reads a page of task events by barn, newest
    # first, then those events' rows. Each is guarded on its own: one refused never stops another, or those after.
    # Phone notifications PR 1: the phone sender reads recent notices by event type and time, and its pushes waiting
    # for quiet hours by channel, state and time (core/phone_notifications); each push's own row is keyed by _id.
    for collection, keys in (("notifications", [("event_id", 1)]),
                             (DELIVERY_COLLECTION, [("event_id", 1), ("channel", 1)]),
                             ("task_events", [("barn_id", 1), ("occurred_at", -1)]),
                             ("notifications", [("event_type", 1), ("created_at", 1)]),
                             (DELIVERY_COLLECTION, [("channel", 1), ("state", 1), ("until", 1)])):
        try:
            await db[collection].create_index(keys)
        except Exception:
            logger.exception("Could not create delivery ledger index on %s", collection)
    # Last and guarded: a failure here must never stop the indexes above.
    try:
        await ensure_push_proof_claim_indexes(db)
    except Exception:
        logger.exception("Could not create push proof claim indexes")


async def ensure_push_proof_claim_indexes(db) -> None:
    """One claim per person and request id; a request id only has to outlive a retry,
    so claims go after a day."""
    await db[PUSH_PROOF_REQUEST_COLLECTION].create_index([("user_id", 1), ("request_id", 1)], unique=True)
    await db[PUSH_PROOF_REQUEST_COLLECTION].create_index("claimed_at_dt", expireAfterSeconds=86400)


# ---------- router ----------

def build_sms_webhook_router(db) -> APIRouter:
    router = APIRouter()

    @router.post("/notifications/sms/inbound", dependencies=[Depends(_require_urlencoded)])
    async def sms_inbound(
        request: Request,
        From: str = Form(...),  # noqa: N803 - Twilio form key
        Body: str = Form(""),  # noqa: N803 - Twilio form key
        MessageSid: str = Form(""),  # noqa: N803 - Twilio form key
        OptOutType: str = Form(""),  # noqa: N803 - Twilio form key (Advanced Opt-Out)
    ):
        _validate_twilio_signature(request, await _twilio_form_params(request))
        phone_e164 = _normalize_phone(From)
        body = (Body or "").strip().upper()
        now = _iso(_now())
        phone_hash = _hash_value(phone_e164)
        # F-36-1 (Directive 36, 11 Oct 2026): with Advanced Opt-Out enabled on
        # the Messaging Service, Twilio answers STOP/START/HELP itself with the
        # app's own wording and forwards the keyword here with ``OptOutType``
        # set. The app still records the keyword and flips the preference, but
        # returns an empty TwiML document so the member gets one reply, and so
        # the app never tries to text a number Twilio has just opted out.
        provider_replied = bool((OptOutType or "").strip())
        await db.sms_delivery_events.insert_one({
            "id": _new_id(),
            "message_sid": MessageSid,
            "direction": "inbound",
            "phone_hash": phone_hash,
            "keyword": body[:20],
            "provider_replied": provider_replied,
            "created_at": now,
        })

        def _reply(message: str) -> Response:
            if provider_replied:
                return Response(content="", media_type="application/xml")
            return _twiml(message)
        if body in {"STOP", "STOPALL", "UNSUBSCRIBE", "CANCEL", "END", "QUIT"}:
            await db.notification_preferences.update_many(
                {"sms_phone_hash": phone_hash},
                {"$set": {
                    "sms_enabled": False,
                    "sms_consent_status": "opted_out",
                    "sms_consent_updated_at": now,
                    "updated_at": now,
                }},
            )
            await db.sms_consent_records.insert_one({
                "id": _new_id(),
                "phone_hash": phone_hash,
                "status": "opted_out",
                "source": "twilio_keyword",
                "keyword": body,
                "created_at": now,
            })
            return _reply(SMS_OPTOUT_MESSAGE)
        if body in {"START", "YES", "UNSTOP"}:
            await db.notification_preferences.update_many(
                {"sms_phone_hash": phone_hash},
                {"$set": {
                    "sms_enabled": True,
                    "sms_consent_status": "opted_in",
                    "sms_consent_source": "twilio_keyword",
                    "sms_consent_language": SMS_OPTIN_MESSAGE,
                    "sms_consent_updated_at": now,
                    "updated_at": now,
                }},
            )
            await db.sms_consent_records.insert_one({
                "id": _new_id(),
                "phone_hash": phone_hash,
                "status": "opted_in",
                "source": "twilio_keyword",
                "keyword": body,
                "consent_language": SMS_OPTIN_MESSAGE,
                "created_at": now,
            })
            return _reply(SMS_OPTIN_MESSAGE)
        if body == "HELP":
            return _reply(SMS_HELP_MESSAGE)
        return Response(content="", media_type="application/xml")

    @router.post("/notifications/sms/status", dependencies=[Depends(_require_urlencoded)])
    async def sms_status_callback(
        request: Request,
        MessageSid: str = Form(""),  # noqa: N803 - Twilio form key
        MessageStatus: str = Form(""),  # noqa: N803 - Twilio form key
        To: str = Form(""),  # noqa: N803 - Twilio form key
        ErrorCode: str = Form(""),  # noqa: N803 - Twilio form key
    ):
        _validate_twilio_signature(request, await _twilio_form_params(request))
        phone_e164 = _normalize_phone(To) if To else None
        await db.sms_delivery_events.insert_one({
            "id": _new_id(),
            "message_sid": MessageSid,
            "direction": "status_callback",
            "status": MessageStatus,
            "phone_hash": _hash_value(phone_e164),
            "error_code": ErrorCode or None,
            "created_at": _iso(_now()),
        })
        return {"ok": True}

    return router


def build_router(db, get_current_user, *, include_sms_webhooks: bool = True) -> APIRouter:
    router = APIRouter()

    @router.get("/notifications")
    async def list_notifications(user=Depends(get_current_user),
                                  unread_only: bool = False, limit: int = 50, view: str = "all"):
        # FF-29-R001: All / Unread / Action needed. Unread is the read marker;
        # Action needed is the state of each record in its own domain, read or
        # not (core/notification_actions.py), so the two never settle each other.
        from core import notification_actions as actions
        if view not in ("all", "unread", "action"):
            raise HTTPException(422, "view must be all, unread or action")
        size = min(limit, 200)
        q = {"user_id": user["id"]}
        if unread_only or view == "unread":
            q["read_at"] = None
        if view == "action":
            q["event_type"] = {"$in": sorted(actions.tracked())}
            candidates = await db.notifications.find(q, {"_id": 0}).sort("created_at", -1).limit(200).to_list(200)
            items = [n for n in await actions.annotate(db, candidates, user) if n.get("action_needed")][:size]
        else:
            items = await actions.annotate(
                db, await db.notifications.find(q, {"_id": 0}).sort("created_at", -1).limit(size).to_list(size), user)
        # A medication-error notice written before #1508 named every horse on its task in one shared title; shown
        # with the generic words instead, as nothing records which of those horses this reader was told about. A
        # guardian's copy keeps its "For <name>" prefix (core/in_app_notices), so it still says which child.
        from core import care_dose_outcomes as dose_outcomes
        items = [{**n, "title": dose_outcomes.generic_title(n)}
                 if n.get("event_type") == dose_outcomes.NOTICE_EVENT and not n.get(dose_outcomes.TITLE_SCOPED) else n
                 for n in items]
        # A task's own title, decided again from the reader's access now (core/task_event_scope).
        from core import task_event_scope
        items = await task_event_scope.for_reader(db, items, _summarize)
        unread = await db.notifications.count_documents({"user_id": user["id"], "read_at": None})
        # Every notification opens its related page (core/notification_links.py).
        return {"items": await _with_links(db, user, items), "unread": unread, "view": view}

    @router.post("/notifications/{notif_id}/read")
    async def mark_read(notif_id: str, user=Depends(get_current_user)):
        r = await db.notifications.update_one(
            {"id": notif_id, "user_id": user["id"]},
            {"$set": {"read_at": _iso(_now())}},
        )
        if r.matched_count == 0:
            raise HTTPException(404, "Notification not found")
        return {"ok": True}

    @router.post("/notifications/read-all")
    async def mark_all_read(user=Depends(get_current_user)):
        await db.notifications.update_many(
            {"user_id": user["id"], "read_at": None},
            {"$set": {"read_at": _iso(_now())}},
        )
        return {"ok": True}

    # FF-29-R002 (COMMS_FEATURES=recipient_quiet_hours): the recipient's own
    # quiet hours, or the barn's, with a preview of the coming windows.
    async def _quiet_hours_view(user) -> dict:
        from core import recipient_quiet_hours as rqh
        from core.tenancy import resolve_barn_id
        prefs = await _get_user_prefs(db, user["id"])
        settings = await rqh.windows_for(db, user["id"], resolve_barn_id(user), prefs=prefs)
        return {"choice": prefs.get("quiet_hours") or {"source": rqh.SOURCE_BARN}, "preview": rqh.preview(settings)}

    @router.get("/notifications/quiet-hours")
    async def get_quiet_hours(user=Depends(get_current_user)):
        from core import recipient_quiet_hours as rqh
        if not rqh.enabled():
            raise HTTPException(404, "Not found")
        return await _quiet_hours_view(user)

    @router.put("/notifications/quiet-hours")
    async def put_quiet_hours(body: QuietHoursIn, user=Depends(get_current_user)):
        from core import recipient_quiet_hours as rqh
        if not rqh.enabled():
            raise HTTPException(404, "Not found")
        try:
            choice = rqh.validate(body.model_dump())
        except ValueError as exc:
            raise HTTPException(422, str(exc))
        choice["updated_at"] = _iso(_now())
        await db.notification_preferences.update_one(
            {"user_id": user["id"]}, {"$set": {"quiet_hours": choice}, "$setOnInsert": {"user_id": user["id"]}}, upsert=True)
        return await _quiet_hours_view(user)

    # FF-29-R009 (COMMS_FEATURES=owner_update_email): how routine owner
    # updates reach this person by email: daily digest, each update, or off.
    @router.get("/notifications/owner-update-email")
    async def get_owner_update_email(user=Depends(get_current_user)):
        from core import owner_update_email as oue
        if not oue.enabled():
            raise HTTPException(404, "Not found")
        return {**oue.choice(await _get_user_prefs(db, user["id"])), "options": list(oue.CADENCES),
                "daily_digest_available": oue.DAILY_DIGEST_AVAILABLE}

    @router.put("/notifications/owner-update-email")
    async def put_owner_update_email(body: OwnerUpdateEmailIn, user=Depends(get_current_user)):
        from core import owner_update_email as oue
        if not oue.enabled():
            raise HTTPException(404, "Not found")
        prefs = await _get_user_prefs(db, user["id"])
        current = oue.choice(prefs)
        if body.cadence != current["cadence"] or current["changed_at"] is None:
            # The moment of the change is what keeps "each" from replaying earlier updates;
            # the earlier choices tell the daily digest what applied when each update was published.
            update = {"$set": {"owner_update_email": body.cadence, "owner_update_email_changed_at": _iso(_now())},
                      "$setOnInsert": {"user_id": user["id"]}}
            if body.cadence != current["cadence"]:
                # The default applied since always before the first recorded choice.
                entries = [{"cadence": current["cadence"], "since": current["changed_at"]}]
                if not prefs.get(oue.HISTORY):
                    entries = [{"cadence": oue.DEFAULT, "since": None}] + (entries if current["changed_at"] else [])
                update["$push"] = {oue.HISTORY: {"$each": entries, "$slice": -oue.HISTORY_KEPT}}
            await db.notification_preferences.update_one({"user_id": user["id"]}, update, upsert=True)
        return {**oue.choice(await _get_user_prefs(db, user["id"])), "options": list(oue.CADENCES),
                "daily_digest_available": oue.DAILY_DIGEST_AVAILABLE}

    # Phone notifications PR 1 (COMMS_FEATURES=phone_notifications): which same-day changes reach this person's
    # phone. The safety class always does and is never stored (core/phone_notifications). Not there while it is off.
    @router.get("/notifications/phone")
    async def get_phone(user=Depends(get_current_user)):
        from core import phone_notifications as phone
        if not phone.enabled():
            raise HTTPException(404, "Not found")
        return phone.view(await _get_user_prefs(db, user["id"]))

    @router.put("/notifications/phone")
    async def put_phone(request: Request, user=Depends(get_current_user)):
        from core import phone_notifications as phone
        if not phone.enabled():
            raise HTTPException(404, "Not found")
        try:
            body = await request.json()
        except ValueError:
            raise HTTPException(422, phone.UNKNOWN_CHOICE)
        try:
            changes = phone.parse_update(body)
        except phone.SafetyLocked:
            raise HTTPException(400, phone.SAFETY_REFUSAL)
        except ValueError as exc:
            raise HTTPException(422, str(exc))
        # Only what was sent, each choice by its own path (FF-29-R006, as the preferences save below writes only its
        # own fields, and never this one): no save here undoes another screen's change, or a STOP.
        await db.notification_preferences.update_one(
            {"user_id": user["id"]},
            {"$set": {**{f"phone.same_day.{event}": on for event, on in changes.items()},
                      "phone.updated_at": _iso(_now())},
             "$setOnInsert": {"user_id": user["id"]}}, upsert=True)
        return phone.view(await _get_user_prefs(db, user["id"]))

    @router.get("/notifications/preferences")
    async def get_prefs(user=Depends(get_current_user)):
        return await _get_user_prefs(db, user["id"])

    @router.put("/notifications/preferences")
    async def put_prefs(body: NotificationPrefsIn, user=Depends(get_current_user)):
        incoming = getattr(body, "model_extra", None) or {}
        if any(str(key).startswith("sms_") for key in incoming):
            raise HTTPException(400, "Use /notifications/sms-consent to change SMS preferences")
        # FF-29-R006: this save writes only the fields it was sent. It used to write every
        # field back, SMS consent included, from a read taken before the write, so a STOP,
        # an SMS opt-out or another screen's change that landed in between was undone.
        # Defaults fill a row only when this save creates it: `_get_user_prefs` and the
        # modules that read the row directly treat a missing field as its default.
        sent = {
            key: value
            for key, value in body.model_dump(exclude_unset=True).items()
            if key not in incoming
        }
        sent["user_id"] = user["id"]
        sent["updated_at"] = _iso(_now())
        new_row = {key: value for key, value in _default_prefs(user["id"]).items() if key not in sent}
        await db.notification_preferences.update_one(
            {"user_id": user["id"]}, {"$set": sent, "$setOnInsert": new_row}, upsert=True,
        )
        return await _get_user_prefs(db, user["id"])



    @router.put("/notifications/sms-consent")
    async def put_sms_consent(body: SmsConsentIn, user=Depends(get_current_user)):
        phone_e164 = _normalize_phone(body.phone_number) if body.sms_enabled else None
        if body.sms_enabled and not phone_e164:
            raise HTTPException(400, "Phone number is required for SMS opt-in")
        now = _iso(_now())
        status = "opted_in" if body.sms_enabled else "opted_out"
        source = (body.source or "contact_preferences")[:80]
        phone_hash = _hash_value(phone_e164)
        pref_update = {
            "user_id": user["id"],
            "sms_enabled": body.sms_enabled,
            "sms_phone_number": phone_e164,
            "sms_phone_hash": phone_hash,
            "sms_consent_status": status,
            "sms_consent_source": source,
            "sms_consent_language": SMS_CONSENT_LANGUAGE,
            "sms_consent_updated_at": now,
            "updated_at": now,
        }
        await db.notification_preferences.update_one(
            {"user_id": user["id"]}, {"$set": pref_update}, upsert=True,
        )
        await db.sms_consent_records.insert_one({
            "id": _new_id(),
            "user_id": user["id"],
            "role": user.get("role"),
            "barn_id": user.get("barn_id"),
            "phone_hash": phone_hash,
            "status": status,
            "source": source,
            "consent_language": SMS_CONSENT_LANGUAGE,
            "created_at": now,
        })
        return {
            "ok": True,
            "sms_enabled": body.sms_enabled,
            "sms_consent_status": status,
            "sms_phone_hash": phone_hash,
            "sms_consent_language": SMS_CONSENT_LANGUAGE,
        }

    if include_sms_webhooks:
        router.include_router(build_sms_webhook_router(db))

    @router.post("/notifications/sms/proof-send")
    async def sms_proof_send(body: SmsProofSendIn, user=Depends(get_current_user)):
        # Audit batch 3: this sends a text to any number through the platform's
        # own Twilio account. It was open to every barn's admin (and tested a
        # platform role on the barn role field). Platform roles only.
        from core.permissions import require_platform_role
        from core import privileged_session
        require_platform_role(user, "super_admin", "platform_admin")
        # P01-D (Codex R-465-M01): a text to an arbitrary number is a sensitive
        # messaging action: a code within the last ten minutes on this sign-in,
        # whichever entry point (this route or the editor-command alias) reached here.
        privileged_session.enforce_step_up(user)
        if not _sms_send_enabled() or not _is_sms_configured():
            raise HTTPException(409, "Twilio SMS sending is not enabled/configured")
        phone_e164 = _normalize_phone(body.phone_number)
        message = _safe_sms_body(body.message or PRIVACY_SAFE_PROOF_MESSAGE)
        now = _iso(_now())
        account_sid = os.environ["TWILIO_ACCOUNT_SID"]
        auth_user, auth_secret = _twilio_basic_auth()
        data = {
            "To": phone_e164,
            "MessagingServiceSid": os.environ["TWILIO_MESSAGING_SERVICE_SID"],
            "Body": message,
        }
        if os.environ.get("TWILIO_STATUS_CALLBACK_URL"):
            data["StatusCallback"] = os.environ["TWILIO_STATUS_CALLBACK_URL"]
        async with httpx.AsyncClient(timeout=15) as client:
            resp = await client.post(
                f"https://api.twilio.com/2010-04-01/Accounts/{account_sid}/Messages.json",
                data=data,
                auth=(auth_user, auth_secret),
            )
        phone_hash = _hash_value(phone_e164)
        body_hash = _hash_value(message)
        event_id = _new_id()
        if resp.status_code >= 400:
            await db.sms_delivery_events.insert_one({
                "id": event_id,
                "direction": "outbound_proof",
                "status": "provider_error",
                "phone_hash": phone_hash,
                "body_hash": body_hash,
                "provider_status": resp.status_code,
                "created_at": now,
            })
            # 36-C (Directive 36): every proof send carries its own audit row.
            await audit.record(
                action="notifications.sms.proof_send", user=user,
                resource_type="sms_delivery_event", resource_id=event_id,
                outcome="failure", status_code=502,
                # "digest" not "hash": the audit scrubber redacts keys containing
                # "hash" (meant for password hashes); these are privacy digests.
                metadata={"recipient_digest": phone_hash, "body_digest": body_hash,
                          "provider_status": resp.status_code},
                _db=db,
            )
            raise HTTPException(502, "Twilio provider send failed")
        payload = resp.json()
        await db.sms_delivery_events.insert_one({
            "id": event_id,
            "message_sid": payload.get("sid"),
            "direction": "outbound_proof",
            "status": payload.get("status"),
            "phone_hash": phone_hash,
            "body_hash": body_hash,
            "created_at": now,
        })
        await audit.record(
            action="notifications.sms.proof_send", user=user,
            resource_type="sms_delivery_event", resource_id=event_id,
            metadata={"recipient_digest": phone_hash, "body_digest": body_hash,
                      "message_sid_digest": _hash_value(payload.get("sid")),
                      "status": payload.get("status")},
            _db=db,
        )
        return {
            "ok": True,
            "message_sid_hash": _hash_value(payload.get("sid")),
            "phone_hash": _hash_value(phone_e164),
            "status": payload.get("status"),
        }

    async def _audit_push_proof(user: dict, record: dict, *, outcome: str, status_code=None) -> None:
        # F-37-1 (Directive 37): every push proof carries its own audit row,
        # digests only ("digest" not "hash": the audit scrubber redacts keys
        # containing "hash").
        await audit.record(
            action="notifications.push.proof_send", user=user,
            resource_type="push_send_attempt", resource_id=record.get("id"),
            outcome=outcome, status_code=status_code,
            metadata={"device_digest": (record.get("token_hash") or "")[:16], "provider": record.get("provider"),
                      "provider_ok": record.get("provider_ok"), "platform_target": "most_recent_device"},
            _db=db,
        )

    async def _send_fcm_proof(user: dict, token_doc: dict, claim: Optional[tuple] = None) -> dict:
        """The founder's push proof through Firebase Cloud Messaging (FD-2026-09-11-02).
        Same generic body, same record shape, no token in the record."""
        if not fcm_push.fcm_configured():
            await _settle_push_proof(claim, "failed")
            raise HTTPException(503, "fcm_not_configured")
        await _refuse_unless_generic(claim)
        now = _iso(_now())
        record = {
            "id": _new_id(),
            "user_id": user["id"],
            "token_hash": token_doc.get("token_hash"),
            "provider": fcm_push.PROVIDER,
            "purpose": "founder_push_proof",
            "privacy_policy": "generic_previews_only",
            "created_at": now,
        }
        try:
            result = await fcm_push.send_message(
                token_doc["push_token"], title=PUSH_PROOF_TITLE, body=PUSH_PROOF_BODY, data=PUSH_PROOF_DATA,
            )
        except Exception:
            # The request may have reached Google before it failed: a retry must not send again.
            await _settle_push_proof(claim, "unknown")
            logger.exception(
                "FCM push proof failed for user=%s device=%s", user.get("id"), token_doc.get("token_hash_short"),
            )
            record.update({"provider_ok": False, "error": "send_failed"})
            await db[PUSH_SEND_COLLECTION].insert_one(record)
            await _audit_push_proof(user, record, outcome="failure", status_code=502)
            raise HTTPException(502, "FCM push proof failed")
        answer = {
            "ok": True,
            "provider": fcm_push.PROVIDER,
            "purpose": "founder_push_proof",
            "token_hash": token_doc.get("token_hash_short"),
            "message": PUSH_PROOF_BODY,
        }
        # Settle before any bookkeeping can fail: accepted replays on retry; only a 4xx
        # is a definite refusal (nothing delivered) that may be sent again. Anything
        # else not OK (a 5xx behind Google's front end, a 2xx without a message name,
        # no status at all) may have been delivered, so it is unknown.
        if result.get("provider_ok"):
            await _settle_push_proof(claim, "sent", answer)
        else:
            refused = 400 <= (result.get("http_status") or 0) < 500
            await _settle_push_proof(claim, "failed" if refused else "unknown")
        record.update({k: v for k, v in result.items() if k != "provider"})
        await db[PUSH_SEND_COLLECTION].insert_one(record)
        await _audit_push_proof(user, record, outcome="success" if result.get("provider_ok") else "failure",
                                status_code=None if result.get("provider_ok") else 502)
        if not result.get("provider_ok"):
            raise HTTPException(502, "FCM push provider rejected proof send")
        return answer

    @router.post("/notifications/push-token")
    async def register_push_token(body: PushTokenIn, user=Depends(get_current_user)):
        await ensure_indexes(db)
        now = _iso(_now())
        token_hash = _token_hash(body.token)
        doc = {
            "user_id": user["id"],
            "barn_id": user.get("barn_id"),
            "role": user.get("role"),
            "provider": body.provider,
            "platform": body.platform,
            "device_id": body.device_id,
            "permission_status": body.permission_status,
            # The token is stored under the provider's own key so the two
            # transports never read each other's tokens.
            "expo_push_token": body.expo_push_token if body.provider == "expo" else None,
            "push_token": body.push_token if body.provider == "fcm" else None,
            "token_hash": token_hash,
            "token_hash_short": token_hash[:12],
            "enabled": body.enabled,
            "privacy_policy": "generic_previews_only",
            "updated_at": now,
        }
        change = {"$set": doc, "$setOnInsert": {"created_at": now}}
        if body.enabled:
            # Re-enabled (for example reclaimed after a reassignment): drop the old reason.
            change["$unset"] = {"disabled_at": "", "disabled_reason": ""}
        await db[PUSH_TOKEN_COLLECTION].update_one(
            {"user_id": user["id"], "token_hash": token_hash},
            change,
            upsert=True,
        )
        if body.enabled:
            # A device token belongs to whoever registered it last. If a
            # sign-out could not disable it (offline, failed), the previous
            # person's row would keep receiving this device's pushes.
            await db[PUSH_TOKEN_COLLECTION].update_many(
                {"token_hash": token_hash, "user_id": {"$ne": user["id"]}, "enabled": True},
                {"$set": {"enabled": False, "disabled_at": now, "disabled_reason": "device_reassigned", "updated_at": now}},
            )
        return {
            "ok": True,
            "provider": body.provider,
            "platform": body.platform,
            "enabled": body.enabled,
            "token_hash": token_hash[:12],
        }

    @router.post("/notifications/push-token/disable")
    async def disable_push_tokens(body: Optional[PushTokenDisableIn] = None, user=Depends(get_current_user)):
        now = _iso(_now())
        query = {"user_id": user["id"], "enabled": True}
        device_id = (body.device_id or "").strip() if body else ""
        if device_id:
            # F-37-1: the founder's Android sign-out (13 Oct) disabled the
            # iPhone too. A sign-out that names its device touches only that
            # device's token; the other phones keep receiving.
            query["device_id"] = device_id
        result = await db[PUSH_TOKEN_COLLECTION].update_many(
            query, {"$set": {"enabled": False, "disabled_at": now, "updated_at": now}},
        )
        return {"ok": True, "disabled_count": result.modified_count, "scope": "device" if device_id else "account"}

    @router.post("/notifications/push-proof/send-me")
    async def send_push_proof_to_self(body: Optional[PushProofIn] = None, user=Depends(get_current_user)):
        # A7 (12 Oct 2026): the founder's on-device proof. The founder's barn
        # role is horse_owner and their platform role is super_admin, so the
        # platform roles may fire it as well as a barn's admin or manager. It
        # only ever sends to the caller's own registered device.
        from core.logging_config import mark_platform_gated
        from core.permissions import has_platform_role
        if user.get("role") not in ("admin", "barn_manager"):
            if not has_platform_role(user, "super_admin", "platform_admin"):
                raise HTTPException(403, "Admin/Manager or platform role only")
            mark_platform_gated()  # role passed: this request's unnamed audit rows, refusals too, go to the platform
            # P01-D (D-03; R-465-02): when the authority comes from the platform
            # role, the request must be on a privileged session. No step-up: the
            # proof goes only to the caller's own registered device
            # (privileged_session.VERDICT_ONLY_PLATFORM_BRANCHES).
            from core import privileged_session
            privileged_session.enforce(user)
            privileged_session.touch_activity(user)
        token_doc = await db[PUSH_TOKEN_COLLECTION].find_one(
            {"user_id": user["id"], "enabled": True},
            sort=[("updated_at", -1)],
        )
        if not token_doc:
            raise HTTPException(404, "No enabled push token registered")
        request_id = body.request_id if body else None
        if not request_id or not await _claim_index_ready():
            # No id, or no unique index to make a claim safe: send as before, write no claim.
            return await _send_proof(user, token_doc)
        replay, lease = await _claim_push_proof(user["id"], request_id)
        if replay is not None:
            return replay
        claim = (user["id"], request_id, lease)
        try:
            result = await _send_proof(user, token_doc, claim)
        except BaseException:
            # The senders settle every outcome they know (sent, failed, unknown). A claim
            # still "sending" here means one they could not record, for example the settle
            # write itself failed after the provider accepted, so it is unknown, never
            # failed: a retry then answers 409 and sends nothing.
            await _settle_push_proof(claim, "unknown")
            raise
        await _settle_push_proof(claim, "sent", result)
        return result

    claim_index = {"ready": False}

    async def _claim_index_ready() -> bool:
        if claim_index["ready"]:
            return True
        try:
            await ensure_push_proof_claim_indexes(db)
        except Exception:
            logger.warning("push proof claim index unavailable; proof sends without a claim", exc_info=True)
            return False
        claim_index["ready"] = True
        return True

    async def _refuse_unless_generic(claim: Optional[tuple]) -> None:
        try:
            _require_generic_push(PUSH_PROOF_TITLE, PUSH_PROOF_BODY, PUSH_PROOF_DATA)
        except BaseException:
            await _settle_push_proof(claim, "failed")  # refused before any provider call
            raise

    async def _settle_push_proof(claim: Optional[tuple], state: str, result: Optional[dict] = None) -> None:
        if not claim:
            return
        change = {"state": state, "updated_at": _iso(_now())}
        if result is not None:
            change["result"] = result
        # Only this request's own claim (its lease), and only while still "sending".
        await db[PUSH_PROOF_REQUEST_COLLECTION].update_one(
            {"user_id": claim[0], "request_id": claim[1], "lease": claim[2], "state": "sending"}, {"$set": change},
        )

    async def _claim_push_proof(user_id: str, request_id: str) -> tuple:
        """Claim this request id for one send, or answer from the earlier one.

        Returns (replay, lease): the earlier result to hand back, or the lease of
        a fresh claim this request now holds.

        Sent: the earlier result comes back with ``replayed`` and nothing is sent.
        Unknown (the provider call failed mid-request, answered 5xx, or a claim
        was left "sending" longer than PUSH_PROOF_STALE_CLAIM, so the phone may
        have it): 409 PUSH_PROOF_UNKNOWN_DETAIL and nothing is sent; the card
        starts a new id. Failed (refused before any provider call, or a provider
        4xx or ticket error; the senders mark it): this request retakes the claim
        and sends again. Still being sent: 409, and the card keeps the id."""
        claims = db[PUSH_PROOF_REQUEST_COLLECTION]
        now = _now()
        lease = _new_id()
        try:
            await claims.insert_one({"user_id": user_id, "request_id": request_id, "state": "sending",
                                     "lease": lease, "claimed_at": _iso(now), "claimed_at_dt": now})
            return None, lease
        except DuplicateKeyError:
            pass
        claim = await claims.find_one({"user_id": user_id, "request_id": request_id}) or {}
        if claim.get("state") == "sent" and isinstance(claim.get("result"), dict):
            return {**claim["result"], "replayed": True}, None
        if claim.get("state") == "unknown":
            raise HTTPException(409, PUSH_PROOF_UNKNOWN_DETAIL)
        # A send left mid-way past the window (worker killed, a stalled call) may
        # have reached the phone: record it unknown rather than send again.
        stale = await claims.update_one(
            {"user_id": user_id, "request_id": request_id, "state": "sending",
             "claimed_at_dt": {"$lt": now - PUSH_PROOF_STALE_CLAIM}},
            {"$set": {"state": "unknown", "updated_at": _iso(now)}},
        )
        if getattr(stale, "modified_count", 0):
            raise HTTPException(409, PUSH_PROOF_UNKNOWN_DETAIL)
        taken = await claims.update_one(
            {"user_id": user_id, "request_id": request_id, "state": "failed"},
            {"$set": {"state": "sending", "lease": lease, "claimed_at": _iso(now), "claimed_at_dt": now}},
        )
        if not getattr(taken, "modified_count", 0):
            raise HTTPException(409, "This proof notification is already being sent. Try again in a moment.")
        return None, lease

    async def _send_proof(user: dict, token_doc: dict, claim: Optional[tuple] = None) -> dict:
        if token_doc.get("provider") == fcm_push.PROVIDER:
            return await _send_fcm_proof(user, token_doc, claim)

        payload = {
            "to": token_doc["expo_push_token"],
            "sound": "default",
            "title": PUSH_PROOF_TITLE,
            "body": PUSH_PROOF_BODY,
            "data": PUSH_PROOF_DATA,
        }
        await _refuse_unless_generic(claim)
        now = _iso(_now())
        record = {
            "id": _new_id(),
            "user_id": user["id"],
            "token_hash": token_doc.get("token_hash"),
            "provider": "expo",
            "purpose": "founder_push_proof",
            "privacy_policy": "generic_previews_only",
            "created_at": now,
        }
        try:
            async with httpx.AsyncClient(timeout=15) as client:
                response = await client.post(EXPO_PUSH_SEND_URL, json=payload)
        except Exception:
            # The request may have reached Expo before it failed: a retry must not send again.
            await _settle_push_proof(claim, "unknown")
            logger.exception(
                "Expo push proof failed for user=%s device=%s",
                user.get("id"),
                token_doc.get("token_hash_short"),
            )
            record.update({"provider_ok": False, "error": "send_failed"})
            await db[PUSH_SEND_COLLECTION].insert_one(record)
            raise HTTPException(502, "Expo push proof failed")
        try:
            provider_payload = response.json() if response.headers.get("content-type", "").startswith("application/json") else {}
        except ValueError:
            provider_payload = {}
        ticket = provider_payload.get("data") if isinstance(provider_payload, dict) else None
        ticket_status = ticket.get("status") if isinstance(ticket, dict) else None
        provider_ok = response.status_code < 400 and ticket_status in (None, "ok")
        answer = {
            "ok": True,
            "provider": "expo",
            "purpose": "founder_push_proof",
            "token_hash": token_doc.get("token_hash_short") or _redact_token_hash(token_doc["expo_push_token"]),
            "message": PUSH_PROOF_BODY,
        }
        # Settle before any bookkeeping can fail: accepted replays on retry; a 4xx or a
        # ticket error (nothing accepted) may be sent again; a 5xx may follow an
        # acceptance behind Expo's front end, so it is unknown.
        if provider_ok:
            await _settle_push_proof(claim, "sent", answer)
        else:
            await _settle_push_proof(claim, "unknown" if response.status_code >= 500 else "failed")
        record.update(
            {
                "http_status": response.status_code,
                "provider_ok": provider_ok,
                "provider_response_shape": "json" if provider_payload else "non_json",
                "ticket_status": ticket_status,
                "ticket_id_present": bool(isinstance(ticket, dict) and ticket.get("id")),
                **_expo_ticket_diagnostics(ticket),
            }
        )
        await db[PUSH_SEND_COLLECTION].insert_one(record)
        if response.status_code >= 400:
            raise HTTPException(502, "Expo push provider rejected proof send")
        if ticket_status and ticket_status != "ok":
            raise HTTPException(502, "Expo push proof ticket returned an error")
        return answer

    @router.get("/notifications/deliveries")
    async def barn_deliveries(response: Response, user=Depends(get_current_user), limit: Optional[str] = None):
        # FF-29-R004 / FF-29-R011 (B30): barn management's read of its own barn's delivery ledger, counts only
        # (core/delivery_ledger_view). Not there while the ledger is off; barn:manage, as the barn's email clock.
        if not _ledger_on():
            raise HTTPException(404, "Not found")
        from core import permissions
        permissions.require(user, "barn:manage")
        from routes.student_guardians import STUDENT_MANAGER_ROLES   # who may add or verify a minor's guardian
        from core import delivery_ledger_view as ledger_view
        response.headers["Cache-Control"] = "no-store, private"
        return await ledger_view.barn_ledger(
            db, user, limit=limit, max_attempts=MAX_DISPATCH_ATTEMPTS, delivery_collection=DELIVERY_COLLECTION,
            guardian_manager=(user.get("role") or "") in STUDENT_MANAGER_ROLES)

    @router.post("/notifications/drain")
    async def manual_drain(user=Depends(get_current_user)):
        # Audit batch 3: one pass dispatches every barn's queued events.
        from core.permissions import require_platform_role
        from core import privileged_session
        require_platform_role(user, "super_admin", "platform_admin")
        # P01-D (Codex R-465-M01): a global drain dispatches every barn's queue.
        privileged_session.enforce_step_up(user)
        # The background dispatcher's mail handle (core/lifespan.py): each event a pass claims is dispatched once, so
        # a pass without it sends none of the emails it claims (the delivery ledger, when on, records each as not
        # configured). Where DISABLE_NOTIFICATIONS switches the dispatcher off, read as lifespan reads it, the pass
        # has no mail handle, so email stays off there; in-app delivery runs either way.
        mail = None
        if os.environ.get("DISABLE_NOTIFICATIONS", "").lower() not in ("1", "true", "yes"):
            from mailer import send as send_email, render as render_email
            mail = {"send": send_email, "render": render_email}
        n = await drain_once(db, mail)
        return {"drained": n}

    from core.notification_editor_commands import register as register_notification_editors
    register_notification_editors(router,db,get_current_user,NotificationPrefsIn,sms_proof_send,SmsProofSendIn,_get_user_prefs)
    return router
