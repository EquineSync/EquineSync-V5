"""core/medication_orders.py — the one path that creates a medication order.

POST /api/medications calls it, and so does an accepted provider recommendation (founder 20b, lead ruling 9 Nov 2026):
the order goes through Care's own rules and no dose is ever recorded here. A dose is a separate write
(POST /api/medication-logs) that this module never makes.

A recommendation passes ``source``. The order stores its kind and id only, and a unique partial index on (source.kind,
source.id) means a retry returns the order already made instead of making a second one. The source names its provider
so a malformed call is caught here, but the provider's account id is never stored: owners and barn staff read these
rows whole, and a decider never reads a provider's account id (4b; lead's ruling, 11 Nov 2026). The recommendation
that source.id names already records who made it.

FF-10-R010 (plan #1700), behind CARE_ORDER_OPERATIONS_ENABLED: a person's order can carry a ``request_id``. A retry with
the same id returns the order it already made, and writes nothing, only after the person's authority for the horse has
been decided again exactly as the first write decided it: someone who has since lost the horse is refused as any write
would be and learns nothing of the order. The same id for other input, another horse or another barn is refused. A
unique partial index on (created_by_user_id, request_id) makes each person's ids their own. Off, a request id is
ignored, as it was before.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import logging
import os
import re
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from fastapi import HTTPException
from pydantic import BaseModel, ValidationError
from pymongo.errors import DuplicateKeyError

from core import audit, barn_scope, medication_givers, refusal_detail
from core.authorship import author_snapshot, strip_snapshot
from core.helpers import clean, new_id
from core.horse_scope import horse_read_filter
from core.onboarding_import_kinds import MEDICATION_DOSAGE_RE  # shared with the CSV import
from core.provider_access import is_provider_user
from core.tenancy import resolve_barn_id

_log = logging.getLogger(__name__)

SOURCE_KINDS = frozenset({"provider_recommendation"})
SOURCE_INDEX = "medication_order_one_per_source"
_source_index_ready: set = set()
REQUEST_INDEX = "medication_order_one_per_request"
_request_index_ready: set = set()


class MedicationIn(BaseModel):
    horse_id: str
    name: str
    dosage: str
    route: Optional[str] = None   # founder C54 (3 Nov 2026): optional, and never filled in for the person
    frequency: str
    start_date: Optional[str] = None
    end_date: Optional[str] = None
    prescribing_vet: Optional[str] = None
    notes: Optional[str] = None
    times: Optional[List[str]] = []


ORDER_FIELDS = tuple(name for name in MedicationIn.model_fields if name != "horse_id")
# The order form's own text fields and the longest each takes (frontend MedicationOrderEntry), for its private draft.
DRAFT_TEXT = {"name": 120, "dosage": 40, "frequency": 120, "route": 60}


def draft_problem(payload: Dict[str, Any]) -> Optional[str]:
    """Why a medication order's private draft can't be kept, or None (CodeRabbit on #2056). Types and lengths only: an
    unsent form need not meet the form's rules yet, and a save it sent is not held to the dose rule again, which may
    have changed since. A save it sent holds what POST /medications needs."""
    def text(value, limit, blank):
        return isinstance(value, str) and len(value) <= limit and (blank or bool(value.strip()))

    def times(value, blank):
        return isinstance(value, list) and all(text(t, 16, blank) for t in value)   # as many as the form takes

    form = payload.get("form")
    if form is not None:
        if any(form.get(key) is not None and not text(form[key], limit, True) for key, limit in DRAFT_TEXT.items()) \
                or ("times" in form and not times(form["times"], True)) \
                or ("givers" in form and not medication_givers.draft_givers_fit(form["givers"])):
            return "A medication order draft keeps the form's own text."
    submission = payload.get("submission")
    if submission is not None:
        body = submission.get("body")
        if not isinstance(body, dict) \
                or not all(text(body.get(key), DRAFT_TEXT[key], False) for key in ("name", "dosage", "frequency")) \
                or (body.get("route") is not None and not text(body["route"], DRAFT_TEXT["route"], True)) \
                or (body.get("times") is not None and not times(body["times"], False)):
            return "A pending medication order names the medicine, the dose and how often, as text."
        if body.get("givers") is not None and not medication_givers.draft_givers_fit(body["givers"]):
            return "A medication order draft keeps the form's own text."
    return None


class MedicationOrderIn(MedicationIn):
    """POST /api/medications's body: an order, and the request id its form sends (read only while
    CARE_ORDER_OPERATIONS_ENABLED is on; checked by create_medication_order, so off it is ignored as before), and who
    may give it (C56: read only while CARE_ORDER_GIVERS_ENABLED is on; core/medication_givers)."""
    request_id: Optional[Any] = None
    givers: Optional[Any] = None


# FF-10-R010 (plan #1700): a person's order carries a request id, and a retry returns the one order it made.
OPERATIONS_ENV = "CARE_ORDER_OPERATIONS_ENABLED"
_REQUEST_ID = re.compile(r"[A-Za-z0-9_-]{8,128}")
REQUEST_ID_INVALID = "Medication request_id is not valid"
# A retry's 409s say what happened, in a code the form acts on: an order was made under this request, so the save it
# kept is settled and is never sent again.
REQUEST_REUSED_CODE = "medication_request_reused"
REQUEST_REUSED = "This request already made a different medication order"
REQUEST_OTHER_BARN_CODE = "medication_request_other_barn"
REQUEST_OTHER_BARN = "This request already made a medication order before the horse moved barns"
# The user's answers of 15 Dec (#1700): each request keeps a record of the order it made, which the old barn's delete
# of what it kept (core/horse_moves.delete_retained) leaves in place, so a retry is never saved a second time. It keeps
# who, which request, which order and where, and a keyed fingerprint of the order: nothing the order says.
REQUEST_RECORDS = "medication_order_requests"
# What makes two saves the same order, fixed so a retry that spans a deploy adding an order field is still the same
# save. Read from the stored order itself: the order is its own proof, and no fingerprint is stored on it.
FINGERPRINT_VERSION = "medication-order-request:v1"
FINGERPRINT_FIELDS = ("horse_id", "name", "dosage", "route", "frequency", "start_date", "end_date", "prescribing_vet",
                      "notes", "times")


def operations_enabled() -> bool:
    return str(os.environ.get(OPERATIONS_ENV, "")).strip().lower() in {"1", "true", "yes", "on"}


def valid_request_id(value: Any) -> bool:
    """8 to 128 letters, digits, hyphens or underscores: a UUID the form makes fits."""
    return isinstance(value, str) and _REQUEST_ID.fullmatch(value) is not None


# Founder C55 (3 Nov 2026), "a, b, and c": barn management, the horse's trainer, a vet with a grant on the horse, and
# the owner may all enter medication orders (the owner side: a minor owner's verified guardian). Off, as before.
AUTHORS_ENV = "CARE_ORDER_AUTHORS_ENABLED"
NOT_AN_AUTHOR = ("Only barn management, the horse's trainer, a vet with access to it, or its owner enter medication "
                 "orders.")


def authors_enabled() -> bool:
    return str(os.environ.get(AUTHORS_ENV, "")).strip().lower() in {"1", "true", "yes", "on"}


# Founder C54 (3 Nov 2026): orders are quick to enter (label, dose, frequency, route, times), nothing filled in for the
# person. The horse profile offers the form where the server says this person may order for the horse; off, 404.
# "Who may give it" is C56's, with the giver check at recording (lead's ruling, 11 Nov 2026): core/medication_givers,
# offered on this form while CARE_ORDER_GIVERS_ENABLED is on.
QUICK_ENTRY_ENV = "CARE_ORDER_QUICK_ENTRY_ENABLED"
REQUIRED_FIELDS = ("name", "dosage", "frequency")


def quick_entry_enabled() -> bool:
    return str(os.environ.get(QUICK_ENTRY_ENV, "")).strip().lower() in {"1", "true", "yes", "on"}


async def quick_entry(db, actor: Dict[str, Any], horse_id: Any) -> Dict[str, Any]:
    """What the horse profile's order form needs: whether this person may enter an order for this horse, decided as the
    write decides it, and the server's dose rule. A refusal is only ``can_order: False``: the probe never says whether a
    horse it can't show exists."""
    from core.tenancy import read_only_for
    # The facility gate refuses the write, never this GET, for someone whose own barn dunning holds read-only.
    if await read_only_for(db, actor):
        return {"can_order": False}
    try:
        found, _basis = await _authorize_order(db, actor, horse_id)
    except HTTPException:
        return {"can_order": False}
    answer = {"can_order": True, "required": list(REQUIRED_FIELDS), "dosage_pattern": MEDICATION_DOSAGE_RE.pattern}
    if operations_enabled() and _private_drafts_work():   # the form sends a request id and keeps a private draft
        answer["operations"] = True
    if medication_givers.enabled():   # C56: who the form offers to name, none chosen
        horse = await db.horses.find_one({"id": found["id"]}, {"_id": 0})
        answer["givers"] = await medication_givers.offered(db, horse) if horse else []
    return answer


def _private_drafts_work() -> bool:
    """The form keeps its save in a private draft before sending it (FF-10-R010), so it is told to only where private
    drafts are configured; elsewhere it works as it does with the switch off. Read when used: input_recovery reads us."""
    from core import input_recovery
    try:
        input_recovery.configuration()
    except HTTPException:
        return False
    return True


async def _vet_holds_grant(db, actor: Dict[str, Any], horse: Dict[str, Any]) -> bool:
    from core import horse_ledger_grants as hlg
    from core.account_memberships import principal_is_current
    if (actor.get("role") or "").strip().lower() != "veterinarian" or not actor.get("id"):
        return False
    grants = await db[hlg.COLLECTION].find(
        {"horse_id": horse["id"], "grantee_user_id": actor["id"], "grant_type": hlg.GRANT_TYPE,
         "category": hlg.CATEGORY_PROVIDER, "status": hlg.STATUS_ACTIVE}, {"_id": 0}).to_list(20)
    if not any(hlg.effective_status(g) == hlg.STATUS_ACTIVE and (not g.get("barn_id") or g.get("barn_id") ==
                                                                 horse.get("barn_id")) for g in grants):
        return False
    person = await db.users.find_one({"id": actor["id"]}, {"_id": 0})
    return principal_is_current(person)


async def order_author_basis(db, actor: Dict[str, Any], horse: Dict[str, Any]) -> Optional[str]:
    """Why this person may enter an order for this horse under C55, or None: "management", "trainer", "vet" or
    "owner_side". Someone the owner removed from the horse is never an author for it."""
    from core.horse_ledger_grants import is_removed_custodian
    barn_id = horse.get("barn_id")
    uid = actor.get("id")
    if not uid or not barn_id or is_removed_custodian(actor, horse):
        return None
    from core import barn_members
    from core.barn_scope import BARN_MANAGEMENT_ROLES
    if uid in await barn_members.members(db, barn_id, BARN_MANAGEMENT_ROLES, only=[uid]):
        return "management"
    from core.community_help import assigned_trainer_id
    if (actor.get("role") or "").strip().lower() == "trainer" and await assigned_trainer_id(db, barn_id, horse) == uid:
        return "trainer"
    if await _vet_holds_grant(db, actor, horse):
        return "vet"
    from core.care_item_instructions import speaks_for_horse, stopped_as_a_minor
    # A minor's own account doesn't act for a horse: their guardian does (C103), as every owner-side write rules.
    if await speaks_for_horse(db, actor, horse, barn_id) and not await stopped_as_a_minor(db, actor, barn_id):
        return "owner_side"
    return None


async def _require_open_barn(db, actor: Dict[str, Any], barn_id: str) -> None:
    """The facility gate checks the person's own barn; an order written into the horse's barn meets the same rule there:
    nothing is written into a disabled barn, nor one dunning holds read-only, except by the horse's owner (founder)."""
    from core.dunning import read_only_enabled
    from core.tenancy import READ_ONLY_DETAIL
    barn = await db.barns.find_one({"id": barn_id}, {"_id": 0, "status": 1, "dunning_restricted": 1,
                                                       "dunning_read_only": 1})
    if not barn:
        return
    if (barn.get("status") or "").strip().lower() == "disabled":
        raise HTTPException(403, "Facility unavailable")
    if (actor.get("role") or "").strip().lower() == "horse_owner":
        return
    if read_only_enabled():
        if barn.get("dunning_read_only") or barn.get("dunning_restricted"):
            raise HTTPException(403, READ_ONLY_DETAIL)
    elif barn.get("dunning_restricted"):   # the gate's words when read-only is off: the older day-60 block
        raise HTTPException(403, "Account access restricted — subscription payment required")


def require_order_writer(actor: Dict[str, Any]) -> None:
    """Care entries are the barn staff's to write (audit finding 13); a provider writes visit notes instead."""
    if is_provider_user(actor):
        raise HTTPException(403, "Service providers must use provider visit notes for RF10 care entries")
    barn_scope.require_barn_staff(actor, "Only barn staff record care entries")


def validate_dosage(dosage: Optional[str]) -> str:
    value = (dosage or "").strip()
    if not MEDICATION_DOSAGE_RE.match(value):
        raise HTTPException(422, "Medication dosage must be numeric with a supported unit")
    return value


def _order_body(horse_id: str, fields: Dict[str, Any]) -> MedicationIn:
    unknown = sorted(set(fields) - set(ORDER_FIELDS))
    if unknown:
        raise HTTPException(422, f"Medication field not recognised: {', '.join(unknown)}")
    try:
        return MedicationIn(horse_id=horse_id, **fields)
    except ValidationError as error:
        first = refusal_detail.detail(error.errors())[0]   # never the refused value itself
        field = first["loc"][0] if first.get("loc") else "order"
        if first.get("type") == "missing":
            raise HTTPException(422, f"Medication {field} is required")
        raise HTTPException(422, f"Medication {field} is not valid")


def _checked_source(source: Optional[Dict[str, Any]]) -> Optional[Dict[str, str]]:
    """The caller's contract, not user input: a malformed source is a bug, so it raises rather than answering 422."""
    if source is None:
        return None
    kind, source_id, provider = source.get("kind"), source.get("id"), source.get("provider_user_id")
    if kind not in SOURCE_KINDS or not isinstance(source_id, str) or not source_id \
            or not isinstance(provider, str) or not provider:
        raise ValueError("medication order source needs a known kind, an id and a provider_user_id")
    return {"kind": kind, "id": source_id}   # never the provider's account id: these rows are read whole


async def ensure_source_index(db) -> None:
    """The index that makes a sourced order one per source. Built on first use; a sourced write refuses without it."""
    key = id(db)
    if key in _source_index_ready:
        return
    try:
        await db.medications.create_index([("source.kind", 1), ("source.id", 1)], unique=True, name=SOURCE_INDEX,
                                          partialFilterExpression={"source.id": {"$type": "string"}})
    except Exception:
        _log.warning("care: could not ensure index %s; sourced orders refused", SOURCE_INDEX, exc_info=True)
        raise HTTPException(503, "Medication orders from a recommendation are unavailable right now")
    _source_index_ready.add(key)


async def ensure_request_index(db) -> None:
    """The index that makes a person's request one order. Built on first use; a request id write refuses without it."""
    key = id(db)
    if key in _request_index_ready:
        return
    try:
        await db.medications.create_index([("created_by_user_id", 1), ("request_id", 1)], unique=True, name=REQUEST_INDEX,
                                          partialFilterExpression={"request_id": {"$type": "string"}})
    except Exception:
        _log.warning("care: could not ensure index %s; orders with a request id refused", REQUEST_INDEX, exc_info=True)
        raise HTTPException(503, "Medication orders can't be saved right now. Nothing was saved; try again shortly.")
    _request_index_ready.add(key)


def _record_id(actor_id: str, request_id: str) -> str:
    return f"{actor_id}/{request_id}"   # a request id never holds "/": one record per person and request


async def _keep_request_record(db, order: Dict[str, Any]) -> None:
    """The record of the order a person's request made. Written once; a second write for the same request keeps it."""
    actor_id, request_id = order.get("created_by_user_id"), order.get("request_id")
    if not (isinstance(actor_id, str) and actor_id and valid_request_id(request_id)):
        return
    await db[REQUEST_RECORDS].update_one({"_id": _record_id(actor_id, request_id)}, {"$setOnInsert": {
        "created_by_user_id": actor_id, "request_id": request_id, "order_id": order.get("id"),
        "horse_id": order.get("horse_id"), "barn_id": order.get("barn_id"), "fingerprint": _record_fingerprint(order),
        "fingerprint_version": _record_fingerprint_version(), "created_at": datetime.now(timezone.utc).isoformat()}},
        upsert=True)


async def keep_request_records(db, horse_id: str, barn_id: str) -> List[str]:
    """Before the old barn deletes what it kept about a horse (core/horse_moves.delete_retained): each of its orders a
    person's request made keeps its record, one missed at the save included, so a retry finds what it made. Returns
    the ids of the orders whose records are kept: the delete removes no other order a request made (deletable_orders),
    so one saved while this runs stays where it was made (CodeRabbit on #2056). Every row is read, however many."""
    # $exists, not $type: the move tests' in-memory store reads only the plainer operators; each row's id is checked below.
    rows = await db.medications.find({"horse_id": horse_id, "barn_id": barn_id, "request_id": {"$exists": True}},
                                     {"_id": 0}).to_list(None)
    kept = []
    for row in rows:
        await _keep_request_record(db, row)
        if row.get("id"):
            kept.append(row["id"])
    return kept


def deletable_orders(horse_id: str, barn_id: str, kept: List[str]) -> Dict[str, Any]:
    """The old barn's orders for a horse that may be deleted: each one no request made, and each one whose request's
    record keep_request_records just kept."""
    return {"horse_id": horse_id, "barn_id": barn_id,
            "$or": [{"request_id": {"$exists": False}}, {"id": {"$in": list(kept)}}]}


async def _moved(db, horse_id: str, barn_id: str, origin: Optional[str]) -> HTTPException:
    """The answer to a retry whose order was made before the horse moved barns: whether the barn it is in now holds the
    copy a move carried (core/horse_moves.carry_health_history), so the form can offer it. Nothing of the copy is
    returned: the person's horse page lists it."""
    copy = await db.medications.find_one({"horse_id": horse_id, "barn_id": barn_id, "carried_origin_id": origin},
                                         {"_id": 0, "id": 1}) if origin else None
    return HTTPException(409, {"code": REQUEST_OTHER_BARN_CODE, "message": REQUEST_OTHER_BARN,
                               "moved_copy": copy is not None})


def _record_secret() -> bytes:
    from core import config   # a server secret, so a record's fingerprint can't be checked by hashing a guessed order
    return str(config.JWT_SECRET).encode("utf-8")


def _record_key() -> bytes:
    return hmac.new(_record_secret(), b"medication-order-request-record:fingerprint", hashlib.sha256).digest()


def _record_fingerprint(order: Dict[str, Any]) -> str:
    """The fingerprint a request's record keeps: the order's fingerprint, keyed. The record outlives the order."""
    return hmac.new(_record_key(), _fingerprint(order).encode("utf-8"), hashlib.sha256).hexdigest()


def _record_fingerprint_version() -> str:
    """The fingerprint's version and which key made it, so a record kept under another key is matched on its horse."""
    key_id = hmac.new(_record_secret(), b"medication-order-request-record:key-id", hashlib.sha256).hexdigest()[:12]
    return f"{FINGERPRINT_VERSION}:hmac:{key_id}"


def _fingerprint(order: Dict[str, Any]) -> str:
    """An order as stored (the horse and the order's fields, the dose and route trimmed), so a retry of the same words is
    the same order and anything else is another. Computed alike from a new save and from the order a request made."""
    words = {k: order.get(k) for k in FINGERPRINT_FIELDS}
    if order.get("givers"):   # only when named (C56), so an order that names no one keeps its fingerprint
        words["givers"] = order["givers"]
    return hashlib.sha256(json.dumps([FINGERPRINT_VERSION, words], sort_keys=True,
                                     separators=(",", ":"), default=str).encode()).hexdigest()


async def _existing_for_request(db, actor_id: str, request_id: str, order: Dict[str, Any],
                                barn_id: str) -> Optional[Dict[str, Any]]:
    """The order this person's request already made, if any. Read only after the person's authority for this horse was
    decided again; another order under the same id, or one in a barn the horse has since left, is refused."""
    row = await db.medications.find_one({"created_by_user_id": actor_id, "request_id": request_id}, {"_id": 0})
    if row is None:
        # Its order may be gone: only the old barn's delete of what it kept removes one, after the horse moved.
        record = await db[REQUEST_RECORDS].find_one({"_id": _record_id(actor_id, request_id)}, {"_id": 0})
        if record is None:
            return None
        same_words = record.get("fingerprint_version") != _record_fingerprint_version() or \
            record.get("fingerprint") == _record_fingerprint(order)   # another version or key: matched on its horse
        if record.get("horse_id") != order["horse_id"] or not same_words:
            raise HTTPException(409, {"code": REQUEST_REUSED_CODE, "message": REQUEST_REUSED})
        raise await _moved(db, order["horse_id"], barn_id, record.get("order_id"))
    if row.get("horse_id") != order["horse_id"] or _fingerprint(row) != _fingerprint(order):
        raise HTTPException(409, {"code": REQUEST_REUSED_CODE, "message": REQUEST_REUSED})
    if row.get("barn_id") != barn_id:   # the horse moved since: the old barn's order stays the old barn's
        raise await _moved(db, order["horse_id"], barn_id, row.get("carried_origin_id") or row.get("id"))
    return strip_snapshot(clean(row))


async def _existing_for(db, source: Dict[str, str], horse_id: str, barn_id: str) -> Optional[Dict[str, Any]]:
    row = await db.medications.find_one({"source.kind": source["kind"], "source.id": source["id"]}, {"_id": 0})
    if row is None:
        return None
    if row.get("horse_id") != horse_id:
        raise HTTPException(409, "This recommendation already made a medication order for another horse")
    if row.get("barn_id") != barn_id:   # the horse moved since: the old barn's order stays the old barn's
        raise HTTPException(409, "This recommendation already made a medication order in another barn")
    return strip_snapshot(clean(row))


async def _authorize_order(db, actor: Dict[str, Any], horse_id: Any):
    """Whether ``actor`` may enter an order for this horse: (the horse, C55's basis or None), else the refusal the write
    answers. The one decision for the write and for the quick-entry probe, which asks it without writing."""
    basis = None
    if authors_enabled():
        # C55: who may enter an order is decided against this horse, wherever the person's own barn is.
        found = await db.horses.find_one({"id": horse_id}, {"_id": 0}) if isinstance(horse_id, str) and horse_id else None
        basis = await order_author_basis(db, actor, found) if found else None
        if not basis:
            seen = await db.horses.find_one(horse_read_filter(actor, {"id": horse_id}), {"_id": 0, "id": 1}) \
                if found and barn_scope.is_barn_staff(actor) else None
            if seen:   # barn staff who can see the horse but may not order for it
                raise HTTPException(403, NOT_AN_AUTHOR)
            raise HTTPException(404, "Horse not found")
        await _require_open_barn(db, actor, found["barn_id"])
    else:
        require_order_writer(actor)
        found = await db.horses.find_one(horse_read_filter(actor, {"id": horse_id}), {"_id": 0, "id": 1, "barn_id": 1}) \
            if isinstance(horse_id, str) and horse_id else None
        if not found:
            raise HTTPException(404, "Horse not found")
    return found, basis


async def create_medication_order(db, actor: Dict[str, Any], *, horse: Dict[str, Any], fields: Dict[str, Any],
                                  source: Optional[Dict[str, Any]] = None, request_id: Any = None,
                                  givers: Any = None) -> Dict[str, Any]:
    """Create one medication order as ``actor`` and return it as POST /api/medications does.

    ``horse`` is read only for its id: the horse is found again under the actor's own barn scope and removed-custodian
    fence; with CARE_ORDER_AUTHORS_ENABLED, by its id, and the actor must be an author for it (order_author_basis), and
    the order belongs to the horse's barn. ``fields`` are MedicationIn's names without horse_id. With ``source``, a second call for the same source
    returns the first order and writes nothing. With ``request_id`` (CARE_ORDER_OPERATIONS_ENABLED on; ignored off), a
    second call by the same person with the same id and the same order returns the first order and writes nothing, once
    the person's authority for the horse is decided again above. With ``givers`` (CARE_ORDER_GIVERS_ENABLED on; ignored
    off), the order names who may give it, each from the horse's pool (core/medication_givers). No dose and no
    medication log is written here.
    """
    checked_source = _checked_source(source)
    if checked_source and request_id is not None:
        raise ValueError("a medication order is made from a source or a person's request id, not both")
    horse_id = (horse or {}).get("id")
    found, basis = await _authorize_order(db, actor, horse_id)   # first, for a retry as for the first write
    order_barn = found.get("barn_id") if basis else resolve_barn_id(actor)
    doc = _order_body(horse_id, fields).model_dump()
    doc["dosage"] = (doc.get("dosage") or "").strip()
    doc["route"] = (doc.get("route") or "").strip() or None   # a blank route is no route, not an empty word
    # C56: part of the order, so a retry naming others is another order; none named stores none (never filled in).
    named = medication_givers.normalized(givers) if medication_givers.enabled() else None
    if named:
        doc["givers"] = named
    request = request_id if operations_enabled() else None
    if request is not None:
        if not valid_request_id(request):
            raise HTTPException(422, REQUEST_ID_INVALID)
        await ensure_request_index(db)
        # Before today's dose rule: a save retried across a deploy that tightened it is still the order it made.
        existing = await _existing_for_request(db, actor.get("id"), request, doc, order_barn)
        if existing is not None:
            return existing
        doc["request_id"] = request
    doc["dosage"] = validate_dosage(doc["dosage"])
    if named:   # after a retry's lookup, as the dose rule: each must be someone who may give this horse's doses now
        await medication_givers.require_in_pool(db, await db.horses.find_one({"id": horse_id}, {"_id": 0}) or {}, named)
    if checked_source:
        await ensure_source_index(db)
        existing = await _existing_for(db, checked_source, horse_id, order_barn)
        if existing is not None:
            return existing
        doc["source"] = checked_source
    doc.update({"id": new_id(), "created_at": datetime.now(timezone.utc).isoformat()})
    doc["barn_id"] = order_barn   # the horse's barn (C55), else the actor's as before
    doc.update(await author_snapshot(db, actor, barn_id=doc["barn_id"]))
    try:
        await db.medications.insert_one(doc)
    except DuplicateKeyError:   # a concurrent retry made it first
        if checked_source:
            existing = await _existing_for(db, checked_source, horse_id, doc["barn_id"])
        elif request is not None:
            existing = await _existing_for_request(db, actor.get("id"), request, doc, doc["barn_id"])
        else:
            raise
        if existing is None:
            raise
        return existing
    if request is not None:
        try:
            await _keep_request_record(db, doc)
        except Exception:   # the order is saved; the old barn's delete keeps a missed record (keep_request_records)
            _log.warning("care: could not keep the record of medication order %s's request", doc["id"], exc_info=True)
    await audit.record(action="medication.order_created", user=actor, barn_id=doc["barn_id"],
                       resource_type="medication", resource_id=doc["id"],
                       metadata={"horse_id": horse_id, **({"author_basis": basis} if basis else {}),
                                 **({"source_kind": checked_source["kind"], "source_id": checked_source["id"]}
                                    if checked_source else {})}, _db=db)
    return strip_snapshot(clean(doc))   # 14d: stored for the owner's history, not returned
