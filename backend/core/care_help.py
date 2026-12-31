"""Staff Need help and care escalation (FF-09-R006).

Need help stays off until a barn manager turns it on and names the
accountable people who receive it. Whether it is on or off, staff can record
what they actually did: the exception lives on the task as before, and a
direct phone or in-person contact with a superior is recorded here.

When it is on, a help request goes to the named people who are still current
admins, managers or trainers of the barn. The record keeps each state
separately and never claims more than happened:

* ``pending_send``: saved, and the inbox notice not yet confirmed written.
* ``sent``: an inbox notice was written for at least one current recipient.
  That is delivery to the inbox, not a response.
* ``acknowledged``: a recipient said they have it.
* ``no_recipient``: nobody current was configured, so nothing was sent and
  coordinators see it as missing configuration.
* ``delivery_failed``: writing the notice failed; the request is kept and the
  person is shown who to contact directly.

No SMS or email is sent, no task is changed and nothing is assumed answered.
The routes mount only when ``CARE_NEED_HELP_ENABLED`` is true for the
environment.

Delivery, acknowledgment and resolution (FF-41-R003) are kept as separate
facts, none standing in for another:

* who was targeted (``recipients``) and, for each, every attempt on each
  channel with its transport result (``delivery_attempts``: written,
  already_written, failed, or not_confirmed when a send stopped before it
  could say);
* who acknowledged (seen), who took responsibility (``responsibility``:
  "I'm handling it"), and the closure (``closure``: resolved or no longer
  needed, by whom, when, with its outcome). An unanswered notice is not proof
  that anyone took responsibility, so until someone does, an urgent request
  answers with ``call_now``: the people to call or find in person.

The barn's emergency number (founder, 8 Nov 2026, item 9: "Barn's own emergency number"): barn management saves
it with the settings, and an urgent request that nobody has taken answers ``call_now_number`` beside ``call_now``,
the number "Call now" dials. It is the barn's number, never a person's. Behind
``CARE_HELP_EMERGENCY_NUMBER_ENABLED``, off: while it is off the setting is refused and never shown, and no answer
carries a number.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import re
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Literal, Mapping, Optional

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from pymongo.errors import DuplicateKeyError

SETTINGS = "care_help_settings"
REQUESTS = "care_help_requests"
CONTACTS = "care_direct_contacts"
RECIPIENT_ROLES = ("admin", "barn_manager", "trainer")
MAX_RECIPIENTS = 10
FUTURE_TOLERANCE = timedelta(minutes=5)


def enabled(env: Optional[Mapping[str, str]] = None) -> bool:
    value = (env if env is not None else os.environ).get("CARE_NEED_HELP_ENABLED") or ""
    return value.strip().lower() in ("1", "true", "yes", "on")


EMERGENCY_ENV = "CARE_HELP_EMERGENCY_NUMBER_ENABLED"
# A phone number as people write it: digits with spaces, dots, dashes or brackets, an optional leading +.
_PHONE = re.compile(r"^\+?[0-9(][0-9 ().-]*$")
# Pasted text: a no-break space for a space, typographic dashes for a hyphen.
_PASTED = str.maketrans({"\u00a0": " ", "\u202f": " ", "\u2009": " ", "\u3000": " ", "\u2010": "-",
                         "\u2011": "-", "\u2012": "-", "\u2013": "-", "\u2014": "-", "\u2015": "-", "\u2212": "-"})
# An international number's country code, then the national trunk zero in brackets: +44 (0)20 7946 0958.
_TRUNK_IN_BRACKETS = re.compile(r"^(\+[0-9]{1,3})[ .-]*\(0\)")
# The trunk zero written as the first digit after the country code's group: +44 020 7946 0958.
_TRUNK_BARE = re.compile(r"^\+[0-9]{1,3}[ .()-]+0")
_REFUSED = "The emergency number must be a phone number of 7 to 15 digits"
logger = logging.getLogger(__name__)


def emergency_number_enabled(env: Optional[Mapping[str, str]] = None) -> bool:
    value = (env if env is not None else os.environ).get(EMERGENCY_ENV) or ""
    return value.strip().lower() in ("1", "true", "yes", "on")


def emergency_number(value: Optional[str]) -> Optional[Dict[str, str]]:
    """The number as written and as dialled (tel:), or None to clear it. 7 to 15 digits (E.164 allows 15). Anything
    that could dial a different number than the one shown is refused rather than guessed: unpaired brackets, an
    empty pair, a trunk zero after a country code (except the usual "+44 (0)20 ...", dialled without it), or "(0)"
    anywhere else."""
    value = (value or "").translate(_PASTED).strip()
    if not value:
        return None
    international = value.startswith("+")
    dialled = _TRUNK_IN_BRACKETS.sub(r"\1", value) if international else value
    digits = re.sub(r"[^0-9]", "", dialled)
    if (not _PHONE.match(value) or not 7 <= len(digits) <= 15 or value.count("(") != value.count(")")
            or "()" in value.replace(" ", "") or "(0)" in dialled.replace(" ", "")):
        raise HTTPException(422, _REFUSED)
    if international and (digits.startswith("0") or _TRUNK_BARE.match(dialled)):
        # Usually a trunk zero (+44 020 ...), which dials a wrong number from abroad. A few countries keep their 0
        # (+39 06 ... for Rome): those can be saved written without spaces after the code. Known limit: +4402...
        # written with no separator is not caught, since +20... (Egypt) looks the same without a country table.
        raise HTTPException(422, "Check the emergency number is written as it is dialled from abroad: most countries "
                                 "drop the 0 after the country code, for example +44 20 7946 0958")
    return {"display": value, "tel": ("+" if international else "") + digits}


def _instant(value: str) -> str:
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if parsed.tzinfo is None or parsed.utcoffset() is None:
            raise ValueError("must include a time zone offset")
        return parsed.astimezone(timezone.utc).isoformat()
    except OverflowError as error:
        raise ValueError("must be a date and time") from error


def _text(value: str, limit: int) -> str:
    value = (value or "").strip()
    if not value:
        raise ValueError("must not be blank")
    if len(value) > limit:
        raise ValueError(f"must be at most {limit} characters")
    return value


class _In(BaseModel):
    model_config = ConfigDict(extra="forbid")


class SettingsIn(_In):
    need_help_enabled: bool
    recipient_user_ids: List[str] = Field(default_factory=list, max_length=MAX_RECIPIENTS)
    # Left out, the saved number stands; null or blank clears it (CARE_HELP_EMERGENCY_NUMBER_ENABLED only).
    emergency_phone: Optional[str] = Field(default=None, max_length=32)


class _Subject(_In):
    operation_id: str = Field(min_length=6, max_length=128, pattern=r"^[A-Za-z0-9_.:-]+$")
    task_id: Optional[str] = Field(default=None, min_length=1, max_length=128)
    horse_id: Optional[str] = Field(default=None, min_length=1, max_length=128)

    @model_validator(mode="after")
    def _about_something(self):
        if self.task_id is None and self.horse_id is None:
            raise ValueError("name the care task or the horse")
        return self


class HelpRequestIn(_Subject):
    urgency: Literal["routine", "urgent"]
    message: str

    @field_validator("message")
    @classmethod
    def _message(cls, value: str) -> str:
        return _text(value, 1000)


class CloseIn(_In):
    kind: Literal["resolved", "no_longer_needed"]
    outcome: str

    @field_validator("outcome")
    @classmethod
    def _outcome(cls, value: str) -> str:
        return _text(value, 1000)


class DirectContactIn(_Subject):
    method: Literal["phone", "in_person"]
    contacted_user_id: Optional[str] = Field(default=None, max_length=128)
    contacted_name: Optional[str] = Field(default=None, max_length=120)
    contacted_at: str
    outcome: str

    @field_validator("contacted_at")
    @classmethod
    def _at(cls, value: str) -> str:
        return _instant(value)

    @field_validator("outcome")
    @classmethod
    def _outcome(cls, value: str) -> str:
        return _text(value, 1000)

    @model_validator(mode="after")
    def _who(self):
        if not self.contacted_user_id and not (self.contacted_name or "").strip():
            raise ValueError("name who was contacted")
        return self


def _fingerprint(body: BaseModel) -> str:
    payload = body.model_dump(exclude={"operation_id"})
    return hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _stable_id(prefix: str, barn_id: str, actor_id: str, operation_id: str) -> str:
    key = json.dumps([prefix, barn_id, actor_id, operation_id], separators=(",", ":"))
    return prefix + "_" + hashlib.sha256(key.encode()).hexdigest()[:32]


def _actor(user: Dict[str, Any]) -> Dict[str, Any]:
    return {"user_id": user["id"], "name": user.get("full_name") or user.get("email"), "role": user.get("role")}


def _public(doc: Dict[str, Any]) -> Dict[str, Any]:
    return {k: v for k, v in doc.items() if k not in ("_id", "fingerprint")}


async def settings(db, barn_id: str) -> Dict[str, Any]:
    row = await db[SETTINGS].find_one({"barn_id": barn_id}, {"_id": 0})
    return row or {"barn_id": barn_id, "need_help_enabled": False, "recipient_user_ids": [],
                   "updated_at": None, "updated_by": None}


async def current_recipients(db, barn_id: str, user_ids: List[str]) -> List[Dict[str, Any]]:
    """The configured people who are still current accountable roles in the barn."""
    if not user_ids:
        return []
    from core.barn_members import members  # home barn and second-barn memberships, current accounts (call time)
    here = await members(db, barn_id, RECIPIENT_ROLES)
    rows = await db.users.find({"id": {"$in": [u for u in user_ids if u in here]}},
                               {"_id": 0, "id": 1, "full_name": 1, "email": 1}).to_list(MAX_RECIPIENTS)
    order = {uid: i for i, uid in enumerate(user_ids)}
    rows.sort(key=lambda r: order.get(r["id"], MAX_RECIPIENTS))
    return [{"user_id": r["id"], "name": r.get("full_name") or r.get("email"), "role": here[r["id"]]}
            for r in rows]


async def status(db, barn_id: str) -> Dict[str, Any]:
    """Settings plus what is missing, for coordinators and the notice table."""
    row = await settings(db, barn_id)
    if emergency_number_enabled():
        row.setdefault("emergency_phone", None)  # present means the setting is offered; null means none saved
    else:
        row.pop("emergency_phone", None)  # dormant: shaped as before, the number in no field or history entry
        if isinstance(row.get("history"), list):
            row["history"] = [{k: v for k, v in h.items() if k != "emergency_phone"} if isinstance(h, dict) else h
                              for h in row["history"]]
    recipients = await current_recipients(db, barn_id, row.get("recipient_user_ids") or [])
    missing = []
    if row.get("need_help_enabled") and not recipients:
        missing.append("Need Help is on but none of its named recipients is a current admin, manager "
                       "or trainer; requests reach nobody")
    elif row.get("need_help_enabled") and len(recipients) < len(row.get("recipient_user_ids") or []):
        missing.append("Some named recipients are no longer current and will not receive requests")
    if emergency_number_enabled() and row.get("need_help_enabled") and not row.get("emergency_phone"):
        missing.append("No barn emergency number is saved, so Call now has no number to dial")
    return {**row, "recipients": recipients, "missing_configuration": missing}


async def save_settings(db, *, user, barn_id: str, body: SettingsIn, now: Optional[datetime] = None):
    now = now or datetime.now(timezone.utc)
    number_given = "emergency_phone" in body.model_fields_set
    if number_given and not emergency_number_enabled():
        raise HTTPException(422, "A barn emergency number cannot be saved here yet")
    number = emergency_number(body.emergency_phone) if number_given else None
    ids = list(dict.fromkeys(body.recipient_user_ids))
    recipients = await current_recipients(db, barn_id, ids)
    current = [r["user_id"] for r in recipients]
    if body.need_help_enabled:
        if not recipients:
            raise HTTPException(422, "Name at least one current admin, manager or trainer to receive help requests")
        if len(current) != len(ids):
            raise HTTPException(422, "Every recipient must be a current admin, manager or trainer of this barn")
    else:
        # Turning it off is never blocked by someone who has since left; the
        # list keeps only the people who are still current.
        ids = current
    stamp = now.isoformat()
    change = {"need_help_enabled": body.need_help_enabled, "recipient_user_ids": ids,
              "changed_at": stamp, "changed_by": _actor(user)}
    fields = {"barn_id": barn_id, "need_help_enabled": body.need_help_enabled, "recipient_user_ids": ids,
              "updated_at": stamp, "updated_by": user["id"]}
    if number_given:
        fields["emergency_phone"] = change["emergency_phone"] = number
    await db[SETTINGS].update_one({"barn_id": barn_id}, {"$set": fields, "$push": {"history": change}}, upsert=True)
    return await status(db, barn_id)


async def with_emergency_number(db, barn_id: str, out: Dict[str, Any]) -> Dict[str, Any]:
    """An answer that says call now also says which number: the barn's emergency number, where one is saved."""
    if "call_now" in out and emergency_number_enabled():
        try:
            number = (await settings(db, barn_id)).get("emergency_phone")
        except Exception:  # the request is saved and its people named: a failed read never turns that into an error
            logger.warning("Need help: the barn emergency number could not be read for barn %s", barn_id,
                           exc_info=True)
            number = None
        if number:
            out["call_now_number"] = number
    return out


async def _check_subject(db, barn_id: str, body: _Subject) -> None:
    if body.task_id is not None:
        task = await db.tasks.find_one({"id": body.task_id, "barn_id": barn_id}, {"_id": 0, "linked_horse_ids": 1})
        if task is None or (body.horse_id and body.horse_id not in (task.get("linked_horse_ids") or [])):
            raise HTTPException(404, "Care task not found")
    if body.horse_id is not None and not await db.horses.find_one({"id": body.horse_id, "barn_id": barn_id},
                                                                   {"_id": 0, "id": 1}):
        raise HTTPException(404, "Horse not found")


async def _write_once(db, collection: str, doc: Dict[str, Any], fingerprint: str):
    """Insert, or return the record this operation already wrote."""
    existing = await db[collection].find_one({"_id": doc["_id"]})
    if existing is not None:
        return _replay(existing, fingerprint)
    try:
        await db[collection].insert_one(dict(doc))
    except DuplicateKeyError:
        winner = await db[collection].find_one({"_id": doc["_id"]})
        if winner is None:
            raise
        return _replay(winner, fingerprint)
    return None


def _replay(existing: Dict[str, Any], fingerprint: str):
    if existing.get("fingerprint") != fingerprint:
        raise HTTPException(409, {"code": "care_help_operation_reused",
                                  "message": "This operation was already saved with different details."})
    return {"record": _public(existing), "replayed": True}


def _off_response() -> HTTPException:
    return HTTPException(409, {"code": "need_help_off",
                               "message": "Need Help is off for this barn. Record the exception on the task "
                                          "and contact your manager directly, then record that contact."})


async def request_help(db, *, user, barn_id: str, body: HelpRequestIn, now: Optional[datetime] = None,
                       notify=None) -> Dict[str, Any]:
    now = now or datetime.now(timezone.utc)
    rid = _stable_id("help", barn_id, user["id"], body.operation_id)
    fingerprint = _fingerprint(body)
    existing = await db[REQUESTS].find_one({"_id": rid})
    if existing is not None:
        return await _resume(db, existing, fingerprint, now, notify)
    config = await settings(db, barn_id)
    if not config.get("need_help_enabled"):
        raise _off_response()
    await _check_subject(db, barn_id, body)
    recipients = [r for r in await current_recipients(db, barn_id, config.get("recipient_user_ids") or [])
                  if r["user_id"] != user["id"]]
    stamp = now.isoformat()
    doc = {"_id": rid, "id": rid, "barn_id": barn_id, "task_id": body.task_id, "horse_id": body.horse_id,
           "operation_id": body.operation_id, "urgency": body.urgency, "message": body.message,
           "requested_by": _actor(user), "requested_at": stamp, "recipients": recipients,
           "state": "no_recipient" if not recipients else "pending_send", "sent_at": None,
           "acknowledged_at": None, "acknowledged_by": None, "delivery_attempts": [],
           "responsibility": None, "closure": None, "fingerprint": fingerprint}
    try:
        await db[REQUESTS].insert_one(dict(doc))
    except DuplicateKeyError:  # a concurrent retry of this operation wrote first
        return await _resume(db, await db[REQUESTS].find_one({"_id": rid}), fingerprint, now, notify)
    return await _deliver(db, doc, now, notify, replayed=False)


async def _resume(db, existing: Dict[str, Any], fingerprint: str, now: datetime, notify) -> Dict[str, Any]:
    """A retry returns the saved request; one that never confirmed delivery tries again."""
    if existing.get("fingerprint") != fingerprint:
        raise HTTPException(409, {"code": "care_help_operation_reused",
                                  "message": "This operation was already saved with different details."})
    return await _deliver(db, existing, now, notify, replayed=True)


async def _deliver(db, doc: Dict[str, Any], now: datetime, notify, *, replayed: bool) -> Dict[str, Any]:
    if doc["state"] in ("pending_send", "delivery_failed") and doc.get("recipients") and not doc.get("closure"):
        try:
            await (notify or _notify)(db, doc, now)
            update = {"state": "sent", "sent_at": now.isoformat()}
        except Exception:  # the request stays; the person is told to call
            update = {"state": "delivery_failed"}
            try:
                await _unconfirmed_attempts(db, doc, now)
            except Exception:  # recording the evidence never blocks telling the person who to call
                pass
        # Only from an unconfirmed state: an acknowledgement that landed while
        # the notices were being written is never overwritten.
        await db[REQUESTS].update_one({"_id": doc["_id"], "state": {"$in": ["pending_send", "delivery_failed"]}},
                                      {"$set": update})
        doc = await db[REQUESTS].find_one({"_id": doc["_id"]})
    return _answer(doc, replayed)


def _answer(doc: Dict[str, Any], replayed: bool) -> Dict[str, Any]:
    out = {"record": _public(doc), "replayed": replayed}
    if doc["state"] in ("pending_send", "no_recipient", "delivery_failed") and not doc.get("closure"):
        # Who to reach directly; the request itself reached nobody for sure.
        out["direct_contact"] = list(doc.get("recipients") or [])
    if doc.get("urgency") == "urgent" and not doc.get("responsibility") and not doc.get("closure"):
        # Nobody has taken it yet, whatever was delivered or seen: call or find them.
        out["call_now"] = list(doc.get("recipients") or [])
    return out


async def _attempt(db, request_id: str, user_id: str, at: str, result: str) -> None:
    await db[REQUESTS].update_one({"_id": request_id}, {"$push": {"delivery_attempts": {
        "user_id": user_id, "channel": "in_app", "at": at, "result": result}}})


async def _unconfirmed_attempts(db, doc: Dict[str, Any], now: datetime) -> None:
    """A send that stopped before saying what happened to a recipient leaves that attempt not_confirmed."""
    stamp = now.isoformat()
    row = await db[REQUESTS].find_one({"_id": doc["_id"]}, {"delivery_attempts": 1}) or {}
    said = {a.get("user_id") for a in row.get("delivery_attempts") or [] if a.get("at") == stamp}
    for recipient in doc.get("recipients") or []:
        if recipient["user_id"] not in said:
            await _attempt(db, doc["_id"], recipient["user_id"], stamp, "not_confirmed")


def notification_id(request_id: str, user_id: str) -> str:
    """One inbox row per request and recipient, so a retry never notifies twice."""
    return "carehelp_" + hashlib.sha256(json.dumps([request_id, user_id]).encode()).hexdigest()[:32]


async def _notify(db, doc: Dict[str, Any], now: datetime) -> None:
    """One inbox notice per recipient, each attempt recorded with its result. Every recipient is tried even when
    one fails; any failure then fails the send, so it is retried."""
    ts = now.isoformat()
    urgent = doc["urgency"] == "urgent"
    who = doc["requested_by"].get("name") or "A team member"
    from core import phone_notifications   # call time: harnesses stub core modules
    # Phone notifications PR 1: an urgent request is a safety push; the title's prefix is words, the row says it.
    flagged = phone_notifications.flags(urgent=urgent)
    failed = False
    for recipient in doc["recipients"]:
        nid = notification_id(doc["id"], recipient["user_id"])
        try:
            from core import in_app_notices  # C47: the one in-app notice writer (call time)
            await in_app_notices.insert_one(db, {
                "_id": nid, "id": nid, "user_id": recipient["user_id"], "event_id": doc["id"], "barn_id": doc.get("barn_id"),
                "event_type": "care.help_requested", "category": "care_help",
                "title": ("Urgent: " if urgent else "") + f"{who} asked for help",
                "summary": doc["message"][:200], "task_id": doc["task_id"],
                "subject_horse_ids": [doc["horse_id"]] if doc["horse_id"] else [],
                "occurred_at": ts, "read_at": None, "created_at": ts, **flagged,
            })
        except DuplicateKeyError:  # this recipient was already told on an earlier attempt
            await _attempt(db, doc["id"], recipient["user_id"], ts, "already_written")
            continue
        except Exception:
            failed = True
            await _attempt(db, doc["id"], recipient["user_id"], ts, "failed")
            continue
        await _attempt(db, doc["id"], recipient["user_id"], ts, "written")
    if failed:
        raise RuntimeError("an inbox notice could not be written")


def _closed(row: Dict[str, Any]) -> HTTPException:
    return HTTPException(409, {"code": "care_help_closed", "message": "This help request is closed.",
                               "closure": row.get("closure")})


async def acknowledge(db, *, user, barn_id: str, request_id: str, now: Optional[datetime] = None):
    now = now or datetime.now(timezone.utc)
    row = await db[REQUESTS].find_one({"_id": request_id, "barn_id": barn_id})
    if row is None:
        raise HTTPException(404, "Help request not found")
    if user["id"] not in {r["user_id"] for r in row.get("recipients") or []}:
        raise HTTPException(403, "Only a recipient of this request can acknowledge it")
    if row.get("acknowledged_at"):
        return {"record": _public(row), "replayed": True}
    if row.get("closure"):
        raise _closed(row)
    stamp = now.isoformat()
    updated = await db[REQUESTS].find_one_and_update(
        {"_id": request_id, "acknowledged_at": None},
        {"$set": {"state": "acknowledged", "acknowledged_at": stamp, "acknowledged_by": _actor(user)}},
        return_document=True)
    if updated is None:  # someone else acknowledged first
        updated = await db[REQUESTS].find_one({"_id": request_id})
        return {"record": _public(updated), "replayed": True}
    return {"record": _public(updated), "replayed": False}


async def take(db, *, user, barn_id: str, request_id: str, now: Optional[datetime] = None):
    """A recipient takes responsibility: "I'm handling it". It says they have it too, if nobody had said so."""
    now = now or datetime.now(timezone.utc)
    row = await db[REQUESTS].find_one({"_id": request_id, "barn_id": barn_id})
    if row is None:
        raise HTTPException(404, "Help request not found")
    if user["id"] not in {r["user_id"] for r in row.get("recipients") or []}:
        raise HTTPException(403, "Only a recipient of this request can take it")
    if row.get("responsibility"):
        return _already_taken(row, user)
    if row.get("closure"):
        raise _closed(row)
    stamp = now.isoformat()
    actor = _actor(user)
    updated = await db[REQUESTS].find_one_and_update(
        {"_id": request_id, "responsibility": None, "closure": None},
        {"$set": {"responsibility": {"by": actor, "at": stamp}}}, return_document=True)
    if updated is None:  # someone else took or closed it first
        latest = await db[REQUESTS].find_one({"_id": request_id})
        if not latest.get("responsibility"):
            raise _closed(latest)
        return _already_taken(latest, user)
    if not updated.get("acknowledged_at"):  # taking it says they have it, unless someone already said so
        await db[REQUESTS].update_one({"_id": request_id, "acknowledged_at": None},
                                      {"$set": {"state": "acknowledged", "acknowledged_at": stamp,
                                                "acknowledged_by": actor}})
        updated = await db[REQUESTS].find_one({"_id": request_id})
    return _answer(updated, False)


def _already_taken(row: Dict[str, Any], user: Dict[str, Any]) -> Dict[str, Any]:
    out = _answer(row, True)
    if row["responsibility"]["by"]["user_id"] != user["id"]:
        out["taken_by_someone_else"] = True  # the first to take it keeps it; this person is told who
    return out


async def close(db, *, user, barn_id: str, request_id: str, body: CloseIn, now: Optional[datetime] = None):
    """The person who asked, the person who took it, or barn management closes it with what happened."""
    from core import barn_scope
    now = now or datetime.now(timezone.utc)
    row = await db[REQUESTS].find_one({"_id": request_id, "barn_id": barn_id})
    if row is None:
        raise HTTPException(404, "Help request not found")
    allowed = {row["requested_by"]["user_id"], ((row.get("responsibility") or {}).get("by") or {}).get("user_id")}
    if user["id"] not in allowed and not barn_scope.is_barn_management(user):
        raise HTTPException(403, "The person who asked, the person handling it, or barn management closes it")
    if row.get("closure"):
        return _closed_again(row, user, body)
    closure = {"kind": body.kind, "outcome": body.outcome, "by": _actor(user), "at": now.isoformat()}
    updated = await db[REQUESTS].find_one_and_update({"_id": request_id, "closure": None},
                                                     {"$set": {"closure": closure}}, return_document=True)
    if updated is None:  # a close landed first, perhaps this same one sent twice
        return _closed_again(await db[REQUESTS].find_one({"_id": request_id}), user, body)
    return _answer(updated, False)


def _closed_again(row: Dict[str, Any], user: Dict[str, Any], body: CloseIn) -> Dict[str, Any]:
    """The same close again is a replay; any other is refused with the closure that stands."""
    done = row["closure"]
    if done["by"]["user_id"] == user["id"] and done["kind"] == body.kind and done["outcome"] == body.outcome:
        return _answer(row, True)
    raise _closed(row)


async def record_contact(db, *, user, barn_id: str, body: DirectContactIn, now: Optional[datetime] = None):
    """A phone or in-person contact, recorded whether or not Need help is on."""
    now = now or datetime.now(timezone.utc)
    if datetime.fromisoformat(body.contacted_at) > now + FUTURE_TOLERANCE:
        raise HTTPException(422, "A contact cannot be recorded for a future time")
    cid = _stable_id("contact", barn_id, user["id"], body.operation_id)
    fingerprint = _fingerprint(body)
    existing = await db[CONTACTS].find_one({"_id": cid})
    if existing is not None:
        return _replay(existing, fingerprint)
    await _check_subject(db, barn_id, body)
    contacted = None
    if body.contacted_user_id:
        person = await db.users.find_one({"id": body.contacted_user_id, "barn_id": barn_id},
                                         {"_id": 0, "id": 1, "full_name": 1, "email": 1, "role": 1})
        if person is None:
            raise HTTPException(404, "That person is not in this barn")
        contacted = {"user_id": person["id"], "name": person.get("full_name") or person.get("email"),
                     "role": person.get("role")}
    doc = {"_id": cid, "id": cid, "barn_id": barn_id, "task_id": body.task_id, "horse_id": body.horse_id,
           "operation_id": body.operation_id, "method": body.method, "contacted": contacted,
           "contacted_name": (body.contacted_name or "").strip() or None, "contacted_at": body.contacted_at,
           "outcome": body.outcome, "recorded_by": _actor(user), "recorded_at": now.isoformat(),
           "fingerprint": fingerprint}
    replay = await _write_once(db, CONTACTS, doc, fingerprint)
    if replay is not None:
        return replay
    return {"record": _public(doc), "replayed": False}


# G-078 (CARE-WF-006, CARE-BR-008): how long a closed request stays in the asker's own list.
MINE_CLOSED_FOR = timedelta(hours=24)


async def my_requests(db, *, user, barn_id: str, now: Optional[datetime] = None,
                      limit: int = 50) -> List[Dict[str, Any]]:
    """The person who asked reads their own requests in this barn, newest first: open ones, and those closed in the
    last ``MINE_CLOSED_FOR``. Each is the answer asking gave (``_answer``), so it says only what was recorded: who
    saw it, who took it, its closure, who to contact while it reached nobody for sure, and who to call or find while
    nobody has taken an urgent one, with the barn's emergency number where one is saved. Nobody else's requests,
    and it reads whether or not the barn has Need Help on: an open request stays visible and closable."""
    now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    since = (now - MINE_CLOSED_FOR).isoformat()
    rows = await db[REQUESTS].find({"barn_id": barn_id, "requested_by.user_id": user["id"],
                                    "$or": [{"closure": None}, {"closure.at": {"$gte": since}}]}
                                   ).sort("requested_at", -1).to_list(limit)
    return [await with_emergency_number(db, barn_id, _answer(row, False)) for row in rows]


async def list_requests(db, *, barn_id: str, limit: int = 100) -> List[Dict[str, Any]]:
    rows = await db[REQUESTS].find({"barn_id": barn_id}).sort("requested_at", -1).to_list(limit)
    return [_public(row) for row in rows]
