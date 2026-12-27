"""Typed owner care requests (FF-11-R002).

The horse's owner side (its owner, a linked owner record, or a minor owner's
verified guardian; core/care_item_instructions.speaks_for_horse) asks for
one of three things, each kept as its own kind:

- ``care_change``: a change to the horse's care. ``ongoing``, or
  ``temporary`` with a start date, an end date, the time zone those dates are
  in, and what should happen afterward (back to the current care, or a review).
- ``service``: an offered service from the barn's catalogue, shown at its
  listed price, or a custom service, shown as "not quoted".
- ``visibility``: a change to who sees the horse's information.

A lessee whose lease grants care requests asks too (founder C70, 8 Nov 2026: "yes"; core.lease_terms
``permits(use="care_request")``, behind ``CARE_LESSEE_CARE_REQUESTS_ENABLED``, off): a care change or a service,
never a change to who sees the horse, which stays the owner's. Their request is marked ``requested_as: "lessee"``
and every notice it causes also reaches the owner (the lease's standing notice: care decisions and any issue with the
horse are always relayed to the owner), the owner's verified guardian in a minor owner's place, as HLC's notices do.
They see, withdraw and are told about only their own requests, and only while their lease still grants the right and
the owner has not removed them from the horse (FD-27). The people told are fixed when the request is made
(``relayed_to``: the owner record's own people, a minor owner's verified guardians in their place; never a payer or
linked account, B7-5). They, and only they while they still stand for the horse, read what the lessee asked and are
told of each later change, so the people who read it and the people told are the same; a later owner is neither.
The barn sees ``requested_as`` on the request, in its audit and in its notices. Messages about a lessee's request are
held (409): the shared message path's recipients are the horse's care contacts, which do not include a lessee.

A request may name up to five of the horse's documents the requester uploaded
(today the horse documents module holds compliance documents only: Coggins,
CVI and vaccination certificates); the details text carries anything else.
An owner sees the barn's one-off offered services, name and listed price only,
to choose from; monthly or recurring items (board and the like) are not
requestable here (founder, 31 Oct 2026).

Submitting records the request and nothing else: it never changes a care
plan, books a service or creates a charge. Review and its decisions are the
barn's (later slices). ``request_id`` makes a resend a replay; the same id for
different input is refused; the receipt route answers "unknown" for an id it
has not recorded, so an uncertain save can be checked before retrying, and
nothing is queued to resend on its own (FF-11-R008).

Messaging and state notices (FF-11-R007):

- Barn management or a trainer writes to the person who asked: an ordinary
  horse-care message, drafted on the client from ``message_draft`` and
  stored only on an explicit send, through Communications' minor-safe path
  (send_message_once over compose_message). It carries
  ``care_owner_request_id``, so the request's conversation is the same
  messages the Inbox and Sent show. An owner starting a message isn't part
  of a request: with COMMS_FEATURES=owner_conversations on, they start one
  about the horse from Messages (core/owner_conversations), unlinked from it.
  An owner's reply through the participant-reply adapter is not linked to
  the request.
- Each state change leaves an in-app notice, never an email or text: on
  submitted, withdrawn and cancelled, the requester (while they still speak
  for the horse) gets a receipt and barn management a notice, never the
  person who acted except as their own receipt. A notice names the horse and
  the kind of request and links to the horse, never the details text. It can
  never fail the change it describes. Clarification and decision states
  notify here when their writers are built.

Withdrawal and cancellation (FF-11-R008): the requester withdraws a request
still submitted; barn management, or the trainer assigned to the horse
(founder, 31 Oct 13:39Z: "Only horses they train"), cancels one with a
reason the requester sees. The same rule decides who reads and messages
about a request. Either closes it for good and keeps every earlier state in
``status_history``. A request leads to no downstream work yet; when decisions
create some, closing a request must list what needs reconciling.

Temporary changes at their end (FF-11-R004): a temporary care change shows its phase by the dates it was
asked for, in the time zone it names (upcoming, in effect, ended), worked out when it is read. Reaching the
end date changes nothing: no instruction goes back and nothing is marked done (QR-077, as Providers'
temporary requests). An ended request the barn has not closed shows "review required" to the barn and to the
requester, whichever ``afterward`` they asked for; barn management or the horse's trainer records the review
(the care plan was updated through its own workflow, or no change is needed, with a note), which changes no
care plan itself. Applying an approved successor waits on the barn's decisions (FF-11-R003).

A replay finishes the notices (FF-11-R010): with ``CARE_OWNER_OPERATIONS_ENABLED`` on, a replayed submit,
withdrawal or cancellation also sends any of that change's notices still missing, under each notice's stable id, so
a notice lost between the write and its send (a crash, a lost answer) is sent on the resend and never twice. A
replayed submit does so only while the request is still submitted. Who is told is worked out as on the first send,
when the resend arrives. With it off, a replay sends nothing, as before.

Off unless ``CARE_OWNER_REQUESTS_ENABLED`` is true for the environment.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import uuid
from datetime import date, datetime, timezone
from zoneinfo import ZoneInfo
from typing import Any, Dict, List, Mapping, Optional

from fastapi import HTTPException

ENV = "CARE_OWNER_REQUESTS_ENABLED"
COLLECTION = "care_owner_requests"
DELETED_NAME = "Deleted User"   # on a request whose sender's account was deleted
CATEGORIES = ("care_change", "service", "visibility")
AFTERWARD = ("return_to_current", "review")
MAX_ATTACHMENTS = 5
_REQUEST_ID = re.compile(r"^[A-Za-z0-9_.:-]{6,128}$")
LABELS = {"care_change": "care change", "service": "service", "visibility": "visibility change"}
END_REVIEW_OUTCOMES = {"care_plan_updated": "the care plan was updated", "no_change": "no change is needed"}
ENDED_NOTE = ("The requested dates have passed. Nothing went back to the earlier care and nothing was marked done "
              "on its own; the barn reviews what happens next.")
NOTICE_CATEGORY = "care_owner_request"
log = logging.getLogger(__name__)


def enabled(env: Optional[Mapping[str, str]] = None) -> bool:
    value = (env if env is not None else os.environ).get(ENV) or ""
    return value.strip().lower() in ("1", "true", "yes", "on")


OPERATIONS_ENV = "CARE_OWNER_OPERATIONS_ENABLED"


def operations_enabled(env: Optional[Mapping[str, str]] = None) -> bool:
    """FF-11-R010: a replay also sends the change's notices still missing. Off unless set."""
    value = (env if env is not None else os.environ).get(OPERATIONS_ENV) or ""
    return value.strip().lower() in ("1", "true", "yes", "on")


def _bad(message: str, code: str = "care_request_invalid") -> HTTPException:
    return HTTPException(422, {"code": code, "message": message})


def _text(value: Any, field: str, limit: int, *, required: bool = True) -> Optional[str]:
    if value is None or (isinstance(value, str) and not value.strip()):
        if required:
            raise _bad(f"{field} is required.")
        return None
    if not isinstance(value, str):
        raise _bad(f"{field} must be text.")
    value = value.strip()
    if len(value) > limit:
        raise _bad(f"{field} must be at most {limit} characters.")
    return value


def _date(value: Any, field: str) -> str:
    try:
        return date.fromisoformat(str(value)).isoformat()
    except (TypeError, ValueError):
        raise _bad(f"{field} must be a date (YYYY-MM-DD).")


def temporary_state(row: Dict[str, Any], now: Optional[datetime] = None) -> Optional[Dict[str, Any]]:
    """Where a temporary care change stands today, by the dates asked for in the time zone it names: upcoming,
    in effect, or ended. An ended request still open (submitted) and not yet reviewed is "review required".
    Worked out when read; nothing is written or restored at the end date."""
    t = row.get("temporary") if row.get("duration") == "temporary" else None
    if not isinstance(t, dict) or not t.get("start_date") or not t.get("end_date"):
        return None
    try:
        today = (now or datetime.now(timezone.utc)).astimezone(ZoneInfo(t.get("timezone") or "UTC")).date().isoformat()
    except Exception:  # noqa: BLE001 - an unreadable zone reads in UTC, never as ended early
        today = (now or datetime.now(timezone.utc)).date().isoformat()
    phase = "upcoming" if today < t["start_date"] else "in_effect" if today <= t["end_date"] else "ended"
    review = row.get("end_review")
    out = {"phase": phase, "today": today, "afterward": t.get("afterward"),
           "review_required": phase == "ended" and row.get("status") == "submitted" and not review,
           "end_review": review}
    if phase == "ended":
        out["note"] = ENDED_NOTE
    return out


def _project(row: Dict[str, Any], now: Optional[datetime] = None) -> Dict[str, Any]:
    keep = ("id", "horse_id", "category", "details", "duration", "temporary", "service", "visibility",
            "price", "attachments", "status", "requested_by", "created_at", "closed")
    out = {k: row.get(k) for k in keep}
    if row.get("requested_as"):
        out["requested_as"] = row["requested_as"]   # C70: the barn sees a lessee's request as one
    if (row.get("requested_by") or {}).get("name") == DELETED_NAME:
        out["sender_deleted"] = True   # ``forget_person``: their words are gone, and nothing reaches them
    out["status_history"] = _history(row)
    out["temporary_state"] = temporary_state(row, now)
    return out


async def view(db, user: Dict[str, Any], row: Dict[str, Any], now: Optional[datetime] = None, *,
               _may_list: Optional[Dict[str, bool]] = None) -> Dict[str, Any]:
    """The request as this reader sees it. FF-31-R006: an attached document's title is the document's own, read now,
    and only while it is still listed and this reader may list the horse's documents (horse_documents
    ``document_refs_for_reader``); otherwise the attachment keeps its id with no title."""
    from core import horse_documents as docs
    out = _project(row, now)
    if out.get("attachments"):
        out["attachments"] = await docs.document_refs_for_reader(db, user, row.get("horse_id"), out["attachments"],
                                                                 id_key="document_id", _may_list=_may_list)
    return out


def _history(row: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Every state the request has been in, oldest first (a request from before the history was kept
    starts with its submission)."""
    return list(row.get("status_history") or [
        {"status": "submitted", "at": row.get("created_at"), "by": (row.get("requested_by") or {}).get("user_id")}])


OWNER, LESSEE = "owner", "lessee"


async def standing(db, user: Dict[str, Any], horse: Dict[str, Any], barn_id: str) -> Optional[str]:
    """Who this person asks as: the owner side (the horse's owner, a linked owner record, or a minor owner's verified
    guardian), a lessee whose lease in effect grants care requests (C70, while that switch is on), or nobody."""
    from core.care_item_instructions import speaks_for_horse
    if await speaks_for_horse(db, user, horse, barn_id):
        return OWNER
    from core import lease_terms
    if not lease_terms.care_requests_offered():
        return None
    from core.horse_ledger_grants import is_removed_custodian
    from core.provider_lessee_reads import is_active_lessee
    if is_removed_custodian(user, horse) or not await is_active_lessee(db, user, horse):
        return None   # FD-27: someone the owner removed is not told or answered, whatever the lease says
    answer = await lease_terms.permits(db, horse_id=horse["id"], person_user_id=user["id"], use="care_request")
    return LESSEE if answer.get("allowed") is True else None


async def _owner_side(db, user: Dict[str, Any], horse: Dict[str, Any], barn_id: str) -> str:
    from core import lease_terms
    from core.care_item_instructions import stopped_as_a_minor
    basis = await standing(db, user, horse, barn_id)
    if basis is None:
        raise HTTPException(403, "Only the horse's owner, guardian, or a lessee whose lease grants care requests can "
                                 "make this request" if lease_terms.care_requests_offered()
                            else "Only the horse's owner or guardian can make this request")
    if await stopped_as_a_minor(db, user, barn_id):
        raise HTTPException(403, "A minor's request is made by their guardian")
    return basis


async def horse_for(db, user: Dict[str, Any], barn_id: str, horse_id: str) -> Dict[str, Any]:
    """The horse as this reader may see it: this barn, not archived, and never to a custodian the
    owner removed (FD-27: the same 404 as another barn's horse)."""
    from core.horse_scope import horse_read_filter
    horse = await db.horses.find_one(
        horse_read_filter({**user, "barn_id": barn_id}, {"id": horse_id, "archived_at": {"$exists": False}}),
        {"_id": 0})
    if not horse:
        raise HTTPException(404, "Horse not found")
    return horse


async def _clean(db, user, horse, barn_id, body: Dict[str, Any]) -> Dict[str, Any]:
    from core.barn_clock import valid_timezone
    allowed = {"request_id", "category", "details", "duration", "temporary", "service", "visibility",
               "attachment_document_ids"}
    extra = sorted(k for k in body if k not in allowed)
    if extra:
        raise _bad(f"Not a request field: {extra[0]}.")
    category = body.get("category")
    if category not in CATEGORIES:
        raise _bad(f"category must be one of: {', '.join(CATEGORIES)}.")
    out: Dict[str, Any] = {"category": category, "details": _text(body.get("details"), "details", 2000),
                           "duration": None, "temporary": None, "service": None, "visibility": None,
                           "price": None}
    present = {k for k in ("duration", "temporary", "service", "visibility") if body.get(k) is not None}
    expected = {"care_change": {"duration", "temporary"}, "service": {"service"}, "visibility": {"visibility"}}[category]
    if present - expected:
        raise _bad(f"A {category} request does not take {sorted(present - expected)[0]}.")
    if category == "care_change":
        duration = body.get("duration") or "ongoing"
        if duration not in ("ongoing", "temporary"):
            raise _bad("duration must be ongoing or temporary.")
        out["duration"] = duration
        if duration == "temporary":
            t = body.get("temporary")
            if not isinstance(t, dict):
                raise _bad("A temporary change needs its start, end, time zone and what happens afterward.")
            start, end = _date(t.get("start_date"), "temporary.start_date"), _date(t.get("end_date"), "temporary.end_date")
            if end < start:
                raise _bad("temporary.end_date must not be before temporary.start_date.")
            tz = t.get("timezone")
            if not isinstance(tz, str) or not valid_timezone(tz):
                raise _bad("temporary.timezone must be a time zone, such as America/New_York.")
            if t.get("afterward") not in AFTERWARD:
                raise _bad(f"temporary.afterward must be one of: {', '.join(AFTERWARD)}.")
            out["temporary"] = {"start_date": start, "end_date": end, "timezone": tz, "afterward": t["afterward"]}
        elif body.get("temporary") is not None:
            raise _bad("An ongoing change has no temporary terms.")
    elif category == "service":
        s = body.get("service")
        if not isinstance(s, dict) or bool(s.get("catalog_item_id")) == bool(s.get("custom")):
            raise _bad("A service request names one catalogue item or describes one custom service.")
        if s.get("catalog_item_id"):
            from routes.billing import CATALOG_COLLECTION, catalog_view
            row = await db[CATALOG_COLLECTION].find_one({"id": s["catalog_item_id"], "barn_id": barn_id}, {"_id": 0})
            item = catalog_view(row) if row else None
            if not item or not item.get("active") or not _one_off(item):
                raise _bad("That service is not offered here.", "care_request_unknown_service")
            out["service"] = {"kind": "offered", "catalog_item_id": item["id"], "description": item["description"]}
            out["price"] = {"state": "listed", "amount": item["unit_amount"],
                            "note": "The barn's listed price, not a quote or a charge."}
        else:
            out["service"] = {"kind": "custom", "description": _text(s.get("custom"), "service.custom", 300)}
            out["price"] = {"state": "not_quoted", "note": "Not quoted. The barn replies with any price."}
    else:
        v = body.get("visibility")
        if not isinstance(v, dict):
            raise _bad("A visibility request says what should be shared and with whom.")
        out["visibility"] = {"what": _text(v.get("what"), "visibility.what", 300),
                             "with_whom": _text(v.get("with_whom"), "visibility.with_whom", 300)}
    ids = body.get("attachment_document_ids") or []
    if not isinstance(ids, list) or len(ids) > MAX_ATTACHMENTS or not all(isinstance(i, str) and i for i in ids):
        raise _bad(f"attachment_document_ids is a list of at most {MAX_ATTACHMENTS} document ids.")
    out["attachments"] = []
    if ids:
        from core import horse_documents as docs
        rows = await db[docs.COLLECTION].find(
            {"id": {"$in": sorted(set(ids))}, "horse_id": horse["id"], "barn_id": barn_id,
             "uploaded_by_user_id": user["id"], "status": docs.STATUS_UPLOADED,
             "archived_at": {"$exists": False}}, {"_id": 0, "id": 1, "title": 1}).to_list(MAX_ATTACHMENTS)
        if len(rows) != len(set(ids)):
            raise _bad("Attach only this horse's documents that you uploaded.", "care_request_bad_attachment")
        out["attachments"] = sorted(({"document_id": r["id"], "title": r.get("title")} for r in rows),
                                    key=lambda a: a["document_id"])
    return out


def _key(barn_id: str, user_id: str, horse_id: str, request_id: str) -> str:
    raw = json.dumps(["care_owner_request", barn_id, user_id, horse_id, request_id])
    return "cor_" + hashlib.sha256(raw.encode()).hexdigest()[:32]


async def submit(db, *, user: Dict[str, Any], barn_id: str, horse_id: str, body: Dict[str, Any],
                 now: Optional[datetime] = None) -> Dict[str, Any]:
    if not isinstance(body, dict):
        raise _bad("The request must be an object.")
    request_id = body.get("request_id")
    if not isinstance(request_id, str) or not _REQUEST_ID.match(request_id):
        raise _bad("request_id must be 6 to 128 letters, digits or . _ : -")
    horse = await horse_for(db, user, barn_id, horse_id)
    basis = await _owner_side(db, user, horse, barn_id)
    fingerprint = hashlib.sha256(json.dumps([horse_id, {k: v for k, v in body.items() if k != "request_id"}],
                                            sort_keys=True, default=str).encode()).hexdigest()
    key = _key(barn_id, user["id"], horse_id, request_id)
    prior = await db[COLLECTION].find_one({"_id": key})
    if prior is not None:  # answered before validating again: a recorded request stays recorded
        if prior.get("fingerprint") != fingerprint:
            raise HTTPException(409, {"code": "care_request_id_reused",
                                      "message": "That request id was already used for a different request."})
        if operations_enabled() and prior.get("status") == "submitted":   # FF-11-R010: a notice lost is sent now
            await notify(db, prior, horse, "submitted", user)
        return {"request": await view(db, user, prior), "replayed": True}
    if basis == LESSEE and body.get("category") == "visibility":
        raise HTTPException(403, {"code": "care_request_owner_only",
                                  "message": "Who sees this horse's information is the owner's to change."})
    # Who is told is fixed before anything is written: a request a lessee makes is always relayed to the owner.
    relayed = await _owners_to_tell(db, horse, exclude=[user["id"]]) if basis == LESSEE else None
    if basis == LESSEE and not relayed:   # nobody on the owner side can be told: the request is not made
        raise HTTPException(409, {"code": "care_request_owner_unreachable",
                                  "message": "The horse's owner can't be told of this request yet, so it was not sent. "
                                             "Ask the barn directly."})
    clean = await _clean(db, user, horse, barn_id, body)
    stamp = (now or datetime.now(timezone.utc)).isoformat()
    row = {"_id": key, "id": key, "barn_id": barn_id, "horse_id": horse_id, **clean, "status": "submitted",
           "requested_by": {"user_id": user["id"], "name": user.get("full_name") or user.get("email")},
           "request_id": request_id, "fingerprint": fingerprint, "created_at": stamp,
           "status_history": [{"status": "submitted", "at": stamp, "by": user["id"]}],
           **({"requested_as": LESSEE, "relayed_to": relayed} if basis == LESSEE else {})}
    from pymongo.errors import DuplicateKeyError
    try:
        await db[COLLECTION].insert_one(dict(row))
    except DuplicateKeyError:  # the same resend raced in
        return await submit(db, user=user, barn_id=barn_id, horse_id=horse_id, body=body, now=now)
    await notify(db, row, horse, "submitted", user)
    return {"request": await view(db, user, row), "replayed": False}


async def receipt(db, *, user: Dict[str, Any], barn_id: str, horse_id: str, request_id: str) -> Dict[str, Any]:
    """Whether a request with this id was recorded: an uncertain save is checked before retrying."""
    horse = await horse_for(db, user, barn_id, horse_id)
    await _owner_side(db, user, horse, barn_id)
    if not isinstance(request_id, str) or not _REQUEST_ID.match(request_id):
        raise _bad("request_id must be 6 to 128 letters, digits or . _ : -")
    row = await db[COLLECTION].find_one({"_id": _key(barn_id, user["id"], horse_id, request_id)})
    return {"state": "recorded", "request": await view(db, user, row)} if row else {"state": "unknown", "request": None}


def reads_all(user: Dict[str, Any], horse: Dict[str, Any], barn_id: str) -> bool:
    """Barn management sees every request in the barn; a trainer only those on horses assigned to them
    (founder, 31 Oct 2026 13:39Z: "Only horses they train")."""
    from core import barn_scope
    from core.leasee_grants import is_assigned_trainer
    if user.get("barn_id") != barn_id:
        return False
    return barn_scope.is_barn_management(user) or is_assigned_trainer(user, horse)


async def list_for(db, *, user: Dict[str, Any], barn_id: str, horse_id: str) -> List[Dict[str, Any]]:
    horse = await horse_for(db, user, barn_id, horse_id)
    q: Dict[str, Any] = {"barn_id": barn_id, "horse_id": horse_id}
    if reads_all(user, horse, barn_id):
        pass  # barn management, and the horse's own trainer, see every request on the horse
    else:
        basis = await standing(db, user, horse, barn_id)
        if basis is None:
            raise HTTPException(404, "Horse not found")
        if basis == OWNER:   # the owner side sees its own requests, and a lessee's request that was relayed to them
            q["$or"] = [{"requested_by.user_id": user["id"]}, {"requested_as": LESSEE, "relayed_to": user["id"]}]
        else:
            q["requested_by.user_id"] = user["id"]  # a lessee sees their own
    rows = await db[COLLECTION].find(q, {"_id": 0}).sort("created_at", -1).to_list(100)
    cache: Dict[str, bool] = {}
    return [await view(db, user, r, _may_list=cache) for r in rows]


def _one_off(item: Dict[str, Any]) -> bool:
    """Founder, 31 Oct 2026: owners ask for one-off services only. Monthly or recurring items (board
    and the like) change through barn management."""
    if item.get("category") == "board":  # a board level, however its billing kind is set
        return False
    return (item.get("billing_kind") or "per_occurrence") == "per_occurrence"


async def offered_services(db, *, user: Dict[str, Any], barn_id: str, horse_id: str) -> Dict[str, Any]:
    """The barn's offered services an owner can ask for: name and listed price only (not a quote). The read runs the
    same check as making a request, so it also says who this reader asks as (``asking_as``: "owner" or "lessee"),
    which the owner's screen needs before a lessee sends: a lessee never asks to change who sees the horse, and their
    request is marked as a lessee's and relayed to the owner side."""
    from routes.billing import CATALOG_COLLECTION, catalog_view
    horse = await horse_for(db, user, barn_id, horse_id)
    basis = await _owner_side(db, user, horse, barn_id)
    rows = await db[CATALOG_COLLECTION].find({"barn_id": barn_id}, {"_id": 0}).to_list(500)
    items = [catalog_view(r) for r in rows]
    return {"items": sorted(({"catalog_item_id": i["id"], "description": i["description"], "listed_amount": i["unit_amount"]}
                             for i in items if i.get("active") and _one_off(i)), key=lambda i: str(i["description"] or "").lower()),
            "asking_as": basis}


# ---------------- request state changes (FF-11-R008) ----------------

async def _visible(db, user: Dict[str, Any], barn_id: str, horse_id: str, rid: str):
    """The request and its horse as this reader may act on them: barn management any request, the
    horse's assigned trainer any request on that horse, the owner side its own. Anyone else gets the
    same 404 as a missing one."""
    horse = await horse_for(db, user, barn_id, horse_id)
    row = await db[COLLECTION].find_one({"id": rid, "barn_id": barn_id, "horse_id": horse_id}) if isinstance(rid, str) else None
    if row is None:
        raise HTTPException(404, "Request not found")
    lead = reads_all(user, horse, barn_id)
    mine = (row.get("requested_by") or {}).get("user_id") == user["id"]
    if not lead and not (mine and await standing(db, user, horse, barn_id) is not None):
        raise HTTPException(404, "Request not found")
    return row, horse, lead, mine


async def _close(db, *, user, barn_id, horse_id, rid, status, reason=None, now=None) -> Dict[str, Any]:
    row, horse, lead, mine = await _visible(db, user, barn_id, horse_id, rid)
    if status == "withdrawn":
        if not mine:
            raise HTTPException(403, "Only the person who asked can withdraw a request")
        await _owner_side(db, user, horse, barn_id)
    elif not lead:
        raise HTTPException(403, "Only barn management or the horse's trainer can cancel a request")
    stamp = (now or datetime.now(timezone.utc)).isoformat()
    closed = {"status": status, "at": stamp, "by": {"user_id": user["id"], "name": user.get("full_name") or user.get("email")},
              "reason": reason}
    entry = {"status": status, "at": stamp, "by": user["id"], **({"reason": reason} if reason else {})}
    # The status is the lock: one change from submitted wins, so the history written with it is whole.
    # (A later writer that adds history while the status stays submitted must $push instead.)
    won = await db[COLLECTION].update_one(   # nor an end review written since this row was read
        {"_id": row["_id"], "status": "submitted", "end_review": row.get("end_review")},
        {"$set": {"status": status, "closed": closed, "status_history": [*_history(row), entry], "updated_at": stamp}})
    if won.matched_count != 1:
        current = await db[COLLECTION].find_one({"_id": row["_id"]})
        done = (current or {}).get("closed") or {}
        if current and current.get("status") == status and (done.get("by") or {}).get("user_id") == user["id"]:
            if operations_enabled():   # FF-11-R010: this change's notice lost before it was sent is sent now
                await notify(db, current, horse, status, user)
            return {"request": await view(db, user, current), "replayed": True}
        if current and current.get("status") == "submitted":   # still open: a review landed since it was read
            raise HTTPException(409, {"code": "care_request_changed", "message": "This request changed meanwhile; reload it."})
        raise HTTPException(409, {"code": "care_request_closed",
                                  "message": f"This request is already {(current or {}).get('status')}; nothing changed."})
    current = {**row, "status": status, "closed": closed, "status_history": [*_history(row), entry]}
    await notify(db, current, horse, status, user)
    return {"request": await view(db, user, current), "replayed": False}


async def withdraw(db, *, user, barn_id: str, horse_id: str, rid: str, now=None) -> Dict[str, Any]:
    """The requester takes back a request the barn has not closed."""
    return await _close(db, user=user, barn_id=barn_id, horse_id=horse_id, rid=rid, status="withdrawn", now=now)


async def cancel(db, *, user, barn_id: str, horse_id: str, rid: str, body: Any, now=None) -> Dict[str, Any]:
    """Barn management or a trainer closes a request, with a reason the requester sees."""
    if not isinstance(body, dict) or set(body) - {"reason"}:
        raise _bad("Cancelling takes a reason and nothing else.")
    reason = _text(body.get("reason"), "reason", 500)
    return await _close(db, user=user, barn_id=barn_id, horse_id=horse_id, rid=rid, status="cancelled",
                        reason=reason, now=now)


# ---------------- when the person who asked deletes their account (core/account_lifecycle._request_modules) ----------

PERSON_FIELDS = ("requested_by.user_id",)
SYSTEM = {"user_id": None, "name": None}   # who closed a request the deletion withdrew


def unforgotten(people: Any) -> Dict[str, Any]:
    """The requests still to clear for ``people``, a deleted account's id or a filter on one. The name goes in the same
    write as everything else, so one that still names them is one not cleared."""
    return {"requested_by.user_id": people, "requested_by.name": {"$ne": DELETED_NAME}}


def _without_the_person(row: Dict[str, Any]) -> Dict[str, Any]:
    """The fields that hold their words or name, cleared. What was asked for stays: its kind, dates, catalogue service,
    price and documents, and all the barn wrote."""
    cleared: Dict[str, Any] = {"requested_by.name": DELETED_NAME, "details": None}
    if (row.get("service") or {}).get("kind") == "custom":
        cleared["service.description"] = None
    if row.get("visibility"):
        cleared["visibility"] = {"what": None, "with_whom": None}
    for signed in ("closed", "end_review"):   # a manager can close or review a request of their own
        if ((row.get(signed) or {}).get("by") or {}).get("user_id") == row["requested_by"]["user_id"]:
            cleared[f"{signed}.by.name"] = DELETED_NAME
    return cleared


def _awaits_the_barn(row: Dict[str, Any]) -> bool:
    """A temporary change that has started and has no end review stays open, so the barn is still asked to review its
    end (``review_required_for``). One whose dates can't be read stays open too."""
    if row.get("duration") != "temporary" or row.get("end_review"):
        return False
    dates = row.get("temporary") or {}
    try:
        date.fromisoformat(dates["start_date"]), date.fromisoformat(dates["end_date"])
    except (KeyError, TypeError, ValueError):
        return True
    return temporary_state(row)["phase"] != "upcoming"


async def _forget(db, row: Dict[str, Any]) -> None:
    cleared = _without_the_person(row)
    if row.get("status") == "submitted" and not _awaits_the_barn(row):
        stamp = datetime.now(timezone.utc).isoformat()
        cleared.update(status="withdrawn", updated_at=stamp,
                       closed={"status": "withdrawn", "at": stamp, "by": SYSTEM, "reason": None},
                       status_history=[*_history(row), {"status": "withdrawn", "at": stamp, "by": None}])
    # As _close: only while it is as it was read, so a review, a cancel or their own withdrawal at this moment is never
    # overwritten, and a name it wrote is never missed.
    done = await db[COLLECTION].update_one(
        {"_id": row["_id"], "status": row.get("status"), "end_review": row.get("end_review")}, {"$set": cleared})
    if not done.matched_count:
        current = await db[COLLECTION].find_one({"_id": row["_id"]})
        if current:
            await _forget(db, current)   # that change stands; the words and the name still go


async def forget_person(db, uid: str) -> None:
    """Clear a person whose account is being deleted, whether or not the feature is on: their words and name go, and a
    request still open is withdrawn by the system with nobody told (``_awaits_the_barn`` says which stay open)."""
    for row in await db[COLLECTION].find(unforgotten(uid)).to_list(None):
        await _forget(db, row)


async def record_end_review(db, *, user, barn_id: str, horse_id: str, rid: str, body: Any,
                            now=None) -> Dict[str, Any]:
    """Barn management or the horse's trainer records what follows a temporary change that has ended: the care plan
    was updated through its own workflow, or no change is needed, with a note the requester sees. Only while review
    is required (ended, still open, not reviewed); it changes no care plan, and the request stays as it is."""
    row, horse, lead, _mine = await _visible(db, user, barn_id, horse_id, rid)
    if not lead:
        raise HTTPException(403, "Only barn management or the horse's trainer can review a temporary change")
    if not isinstance(body, dict) or set(body) - {"outcome", "note"}:
        raise _bad("A review takes an outcome and a note and nothing else.")
    if body.get("outcome") not in END_REVIEW_OUTCOMES:
        raise _bad(f"outcome must be one of: {', '.join(END_REVIEW_OUTCOMES)}.")
    note = _text(body.get("note"), "note", 500)
    stamp_dt = now or datetime.now(timezone.utc)
    state = temporary_state(row, stamp_dt)
    if not state or not state["review_required"]:
        done = (row.get("end_review") or {})
        if done and done.get("outcome") == body["outcome"] and (done.get("by") or {}).get("user_id") == user["id"]:
            return {"request": await view(db, user, row, stamp_dt), "replayed": True}
        raise HTTPException(409, {"code": "care_request_no_review",
                                  "message": "This request has no end to review now (not ended, closed or already "
                                             "reviewed); nothing changed."})
    stamp = stamp_dt.isoformat()
    review = {"outcome": body["outcome"], "note": note, "at": stamp,
              "by": {"user_id": user["id"], "name": user.get("full_name") or user.get("email")}}
    entry = {"status": "end_reviewed", "at": stamp, "by": user["id"], "outcome": body["outcome"]}
    # The status stays submitted, so the history is appended ($push), and only an unreviewed open request takes it.
    # A request from before the history was kept gets its whole history once, its submission included.
    if row.get("status_history"):
        won = await db[COLLECTION].update_one(
            {"_id": row["_id"], "status": "submitted", "end_review": None},
            {"$set": {"end_review": review, "updated_at": stamp}, "$push": {"status_history": entry}})
    else:
        won = await db[COLLECTION].update_one(
            {"_id": row["_id"], "status": "submitted", "end_review": None, "status_history": {"$in": [None, []]}},
            {"$set": {"end_review": review, "updated_at": stamp, "status_history": [*_history(row), entry]}})
    if won.matched_count != 1:
        current = await db[COLLECTION].find_one({"_id": row["_id"]}) or row
        done = current.get("end_review") or {}
        if done.get("outcome") == body["outcome"] and (done.get("by") or {}).get("user_id") == user["id"]:
            return {"request": await view(db, user, current, stamp_dt), "replayed": True}
        raise HTTPException(409, {"code": "care_request_no_review",
                                  "message": "This request changed meanwhile; reload it."})
    current = await db[COLLECTION].find_one({"_id": row["_id"]}) or {**row, "end_review": review}
    await notify(db, current, horse, "end_reviewed", user)
    return {"request": await view(db, user, current, stamp_dt), "replayed": False}


async def review_required_for(db, *, user, barn_id: str, now: Optional[datetime] = None) -> List[Dict[str, Any]]:
    """Barn management: every temporary change in the barn that has ended and waits for review; the horse's
    trainer: those on horses assigned to them. Each horse as the reader may see it (horse_for's fence: this barn,
    not archived, never to a custodian the owner removed), so nobody reads here what a horse's own page refuses."""
    from datetime import timedelta
    from core.horse_scope import horse_read_filter
    if user.get("barn_id") != barn_id:
        return []
    # Only requests whose end could have passed anywhere (UTC today plus a day); the exact end is by each one's zone.
    now = now or datetime.now(timezone.utc)
    latest = (now + timedelta(days=1)).date().isoformat()
    rows = await db[COLLECTION].find({"barn_id": barn_id, "status": "submitted", "duration": "temporary",
                                      "end_review": None, "temporary.end_date": {"$lt": latest}},
                                     {"_id": 0}).sort("created_at", 1).to_list(1000)
    rows = [r for r in rows if (temporary_state(r, now) or {}).get("review_required")]
    hids = sorted({r.get("horse_id") for r in rows if r.get("horse_id")})
    horses = {h["id"]: h for h in await db.horses.find(
        horse_read_filter({**user, "barn_id": barn_id}, {"id": {"$in": hids}, "archived_at": {"$exists": False}}),
        {"_id": 0}).to_list(1000)} if hids else {}
    cache: Dict[str, bool] = {}
    return [await view(db, user, r, now, _may_list=cache) for r in rows
            if r.get("horse_id") in horses and reads_all(user, horses[r["horse_id"]], barn_id)]


# ---------------- in-app notices (FF-11-R007) ----------------

_EVENTS = {
    # event: (requester receipt title, summary), (barn notice title, summary)
    "submitted": (("Care request sent", "Your {label} request for {horse} reached the barn. Nothing changes until "
                                        "the barn answers."),
                  ("New care request for {horse}", "{who} asked for a {label}.")),
    "withdrawn": (("Care request withdrawn", "You withdrew your {label} request for {horse}."),
                  ("Care request withdrawn for {horse}", "{who} withdrew their {label} request.")),
    "cancelled": (("The barn cancelled your care request", "Your {label} request for {horse} was cancelled. Reason: {reason}"),
                  ("Care request cancelled for {horse}", "{actor} cancelled {who}'s {label} request.")),
    "end_reviewed": (("The barn reviewed your temporary change", "Your temporary {label} for {horse} has ended: "
                                                                 "{outcome}."),
                     ("Temporary change reviewed for {horse}", "{actor} reviewed the end of {who}'s temporary change: "
                                                               "{outcome}.")),
}
# A lessee's request, as the owner is told of it (C70; the lease's standing notice).
_OWNER_EVENTS = {
    "submitted": ("Care request about {horse}", "{lessee}, who leases {horse}, asked the barn for a {label}."),
    "withdrawn": ("Care request withdrawn for {horse}", "{lessee}, who leases {horse}, withdrew their {label} request."),
    "cancelled": ("Care request cancelled for {horse}", "{actor} cancelled the {label} request {lessee} made for {horse}."),
    "end_reviewed": ("Temporary change reviewed for {horse}", "{actor} reviewed the end of the temporary change "
                                                              "{lessee} asked for: {outcome}."),
}


_BARN_LESSEE_EVENTS = {
    "submitted": ("New care request for {horse}", "{lessee}, who leases {horse}, asked for a {label}."),
    "withdrawn": ("Care request withdrawn for {horse}", "{lessee}, who leases {horse}, withdrew their {label} request."),
    "cancelled": ("Care request cancelled for {horse}", "{actor} cancelled the {label} request {lessee}, who leases "
                                                        "{horse}, made."),
    "end_reviewed": ("Temporary change reviewed for {horse}", "{actor} reviewed the end of the temporary change "
                                                              "{lessee}, who leases {horse}, asked for: {outcome}."),
}


async def _owners_to_tell(db, horse: Dict[str, Any], exclude: List[Any]) -> List[str]:
    """The horse's owners as HLC tells them: an owner record's own people, a minor owner's verified guardians in
    their place (core.hlc_notices)."""
    from core import hlc_notices
    from core.leasee_grants import OWNER_FIELDS, OWNER_LIST_FIELDS, people_behind
    ids = [horse.get(f) for f in OWNER_FIELDS]
    for field in OWNER_LIST_FIELDS:
        ids.extend(horse.get(field) or [])
    people = await people_behind(db, [i for i in ids if isinstance(i, str) and i])
    return [uid for uid, _as_guardian in await hlc_notices.routed(db, barn_id=horse.get("barn_id"), user_ids=people,
                                                                   exclude=exclude)]


def _requester_link(person: Dict[str, Any], basis: str, horse_id: str) -> str:
    """A page the requester can open. The owner horse page admits a rider only for a horse they own or guard, so a
    rider who asks as a lessee opens the horse's entry on the rider dashboard, which lists each horse they lease."""
    if basis == LESSEE and str(person.get("role") or "").strip().lower() == "rider":
        return f"/dashboard/rider#leased-horse-{horse_id}"
    return f"/owner/horses/{horse_id}"


async def notify(db, row: Dict[str, Any], horse: Dict[str, Any], event: str, actor: Dict[str, Any]) -> int:
    """One in-app notice per current recipient and event: the requester's receipt while they still
    speak for the horse (a lessee, while their lease still grants care requests), barn management (not
    the person who acted), and, for a lessee's request, the horse's owner. In-app only: no email or
    text goes out. Never raises: the state change it describes already stands."""
    from pymongo.errors import DuplicateKeyError
    from core import barn_scope
    from core.horse_ledger_grants import is_removed_custodian
    from core.message_recipients import members
    try:
        requester = (row.get("requested_by") or {}).get("user_id")
        people = await members(db, row["barn_id"], named_ids=[requester] if requester else [], care_roles=[])
        words = {"label": LABELS.get(row.get("category"), "care"), "horse": horse.get("name") or "the horse",
                 "who": (row.get("requested_by") or {}).get("name") or "The owner",
                 "actor": actor.get("full_name") or actor.get("email") or "The barn",
                 "reason": (row.get("closed") or {}).get("reason") or "",
                 "outcome": END_REVIEW_OUTCOMES.get((row.get("end_review") or {}).get("outcome"), "")}
        (r_title, r_summary), (b_title, b_summary) = _EVENTS[event]
        sends = []
        if row.get("requested_as") == LESSEE:   # the barn is told it is a lessee's request
            words["lessee"] = (row.get("requested_by") or {}).get("name") or "The lessee"
            b_title, b_summary = _BARN_LESSEE_EVENTS[event]
        basis = await standing(db, people[requester], horse, row["barn_id"]) if requester in people else None
        if basis is not None:
            sends.append((requester, r_title, r_summary, _requester_link(people[requester], basis, row["horse_id"])))
        if row.get("requested_as") == LESSEE:
            o_title, o_summary = _OWNER_EVENTS[event]
            # The people it was relayed to, while they still are the horse's owner side.
            current = set(await _owners_to_tell(db, horse, exclude=[requester, actor.get("id")]))
            for uid in row.get("relayed_to") or []:
                if uid in current:
                    sends.append((uid, o_title, o_summary, f"/owner/horses/{row['horse_id']}"))
        for uid, person in people.items():
            # FD-27: never a manager the owner removed
            if uid not in (requester, actor.get("id")) and not is_removed_custodian({"id": uid}, horse) \
                    and barn_scope.is_barn_management(person):
                sends.append((uid, b_title, b_summary, f"/horses/{row['horse_id']}"))
        stamp = datetime.now(timezone.utc).isoformat()
        told = set()
        for uid, title, summary, link in sends:
            if uid in told:   # one notice per person and event, whichever way they are reached
                continue
            told.add(uid)
            nid = "ntf_" + uuid.uuid5(uuid.NAMESPACE_URL, f"{row['id']}|{event}|{uid}").hex
            if await db.notifications.find_one({"_id": nid}):
                continue
            try:
                from core import in_app_notices  # C47: the one in-app notice writer (call time)
                await in_app_notices.insert_one(db, {
                    "_id": nid, "id": nid, "user_id": uid, "event_id": row["id"], "barn_id": row.get("barn_id"),
                    "event_type": f"{NOTICE_CATEGORY}.{event}", "category": NOTICE_CATEGORY,
                    "title": title.format(**words)[:200], "summary": summary.format(**words)[:200],
                    "link": link, "link_label": "Open horse", "task_id": None,
                    "subject_horse_ids": [row["horse_id"]], "occurred_at": stamp, "read_at": None, "created_at": stamp})
            except DuplicateKeyError:
                continue  # this recipient was told on an earlier attempt
        return len(told)
    except Exception:  # noqa: BLE001 - the request change stands; the missing notice is logged
        log.exception("care owner request notice %s for %s failed", event, row.get("id"))
        return 0


# ---------------- messages about a request (FF-11-R007) ----------------

def _subject(row: Dict[str, Any], horse: Dict[str, Any]) -> str:
    return f"Care request ({LABELS.get(row.get('category'), 'care')}) for {horse.get('name') or 'your horse'}"[:160]


def _held_for_lessee(row: Dict[str, Any]) -> None:
    if row.get("requested_as") == LESSEE:
        raise HTTPException(409, {"code": "lessee_request_messages_held",
                                  "message": "Messages about a lessee's request are not available yet. The owner is "
                                             "told of the request and of each change; nothing was sent."})


def _held_for_owner_side(lead: bool) -> None:
    if not lead:
        raise HTTPException(403, {"code": "owner_request_messages_held",
                                  "message": "Starting a message from the owner side is not available yet. The barn "
                                             "can write to you about this request; nothing was sent."})


async def message_draft(db, *, user, barn_id: str, horse_id: str, rid: str) -> Dict[str, Any]:
    """What barn staff need to open a private draft to the person who asked: its subject, the horse's
    current care contacts and their version, and the contact that reaches the requester (an owner, or
    the minor owner whose verified guardian asked). Nothing is stored or sent."""
    from core.message_recipients import public_scope, recipient_scope
    row, horse, lead, _mine = await _visible(db, user, barn_id, horse_id, rid)
    _held_for_lessee(row)   # first: true for whoever asks
    _held_for_owner_side(lead)
    scope = await recipient_scope(db, user, horse_id)
    public = public_scope(scope)
    requester = (row.get("requested_by") or {}).get("user_id")
    suggested = [c["user_id"] for c in scope["contacts"]
                 if c["user_id"] == requester or requester in (c.get("recipient_ids") or [])]
    return {"care_owner_request_id": row["id"], "horse_id": horse_id, "subject": _subject(row, horse),
            "contacts": public.get("contacts"), "recipient_context_version": scope["context_version"],
            "suggested_recipient_ids": suggested}


async def send_message(db, *, user, barn_id: str, horse_id: str, rid: str, body: Any, request) -> Dict[str, Any]:
    """An explicit send of a message about a request, through Communications' minor-safe path. A resend
    with the same request_id is the same message (GET /api/messages/send-receipts/{request_id} answers
    an uncertain send)."""
    from core.communication_commands import send_message_once
    from core.helpers import new_id
    from core.message_recipients import prepare_addressed_message
    from core.provider_messaging import compose_message
    allowed = {"request_id", "selected_recipient_ids", "recipient_context_version", "body"}
    if not isinstance(body, dict) or set(body) - allowed:
        raise _bad("A message takes request_id, selected_recipient_ids, recipient_context_version and body.")
    if not isinstance(body.get("request_id"), str) or not re.match(r"^[A-Za-z0-9_-]{6,128}$", body["request_id"]):
        raise _bad("request_id must be 6 to 128 letters, digits, - or _")
    row, horse, lead, _mine = await _visible(db, user, barn_id, horse_id, rid)
    _held_for_lessee(row)   # first: true for whoever asks
    _held_for_owner_side(lead)
    text = _text(body.get("body"), "body", 2000)
    doc = {"horse_id": horse_id, "selected_recipient_ids": body.get("selected_recipient_ids"),
           "recipient_context_version": body.get("recipient_context_version"),
           "subject": _subject(row, horse), "body": text, "visibility": "owner_visible",
           "request_id": body["request_id"], "care_owner_request_id": row["id"]}

    async def compose(db_, user_, doc_, request_, *, new_id):
        return await compose_message(db_, user_, await prepare_addressed_message(db_, user_, doc_), request_, new_id=new_id)
    return await send_message_once(db, user, doc, request, new_id=new_id, compose=compose)


async def messages_for(db, *, user, barn_id: str, horse_id: str, rid: str) -> List[Dict[str, Any]]:
    """The request's conversation: the linked messages this reader would see in their Inbox or Sent. Outside barn staff,
    one that names a minor must pass what the inbox asks of it (participant_message_reads)."""
    from core import barn_scope, participant_message_reads
    from core.minor_communication import message_response_projection, with_minor_reader
    row, _horse, _lead, _mine = await _visible(db, user, barn_id, horse_id, rid)
    q: Dict[str, Any] = {"barn_id": barn_id, "care_owner_request_id": row["id"]}
    clause = barn_scope.message_visibility_clause(await with_minor_reader(db, user))   # founder C47
    if clause:
        q = {"$and": [q, clause]}
    rows = await db.messages.find(q, {"_id": 0}).sort("created_at", -1).to_list(200)  # the newest 200
    rows = await participant_message_reads.readable_rows(db, user, rows)
    from core import attachment_scan
    rows = await attachment_scan.clean_attachments_only(db, rows)   # FF-31-R002 PR B
    return [message_response_projection(r, viewer_id=user.get('id')) for r in reversed(rows)]
