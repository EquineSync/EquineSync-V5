"""FF-30-R002 PR B (COMMS_FEATURES=acknowledgement_receipts; #1701 item 18): an in-house acknowledgement accepted or
refused in the app, bound to the exact stored text version and its hash, with one receipt per request.

The row: "Optional refusal cannot silently prevent unrelated required acceptance; exact language remains downloadable",
and the plan row: "accept and refuse for in-app acknowledgements, bound to version and hash, one receipt per
instrument, never claiming a legal signature".

- Management offers an in-house acknowledgement request (core/document_workflows: arena or facility rules, community
  programme, onboarding policy) in the app. That pins the template's newest stored text version (core/agreement_texts)
  to the request, marks it sent and tells the person it is about in the app. Offering issues the request, so with
  COMMS_FEATURES=approved_template_issuance on, a fresh offer waits on template approval as sending does
  (core/template_approvals).
- Management sees whether the person was told in the app: an offer counts as told only once its notice is written.
  A notice that couldn't be written can be sent again from Forms & Signatures (:func:`retell`), once.
- That person reads exactly the text offered, checked against its hash, and accepts or refuses it, naming the version
  and hash they read. One receipt is written per request, once; accepting completes the request and refusing declines
  it, so the paperwork review reads it as it reads any request. No reason is asked for or kept: the row asks for
  distinct receipts, accepted or refused, and names no reason and nobody who reads one (lead's review of #1950).
- It is never a legal signature (FD-OPS, 4 Sep: DocuSign is canonical for those): the receipt says so, and nothing
  calls it signed.
- A minor's acknowledgement is a guardian's (FD-2026-09-09-19), which is its own flow: it isn't offered here.
"""
from __future__ import annotations

import hashlib
import logging
from datetime import datetime, timezone
from typing import Any, Dict, Iterable, Optional, Tuple

from pymongo.errors import PyMongoError

from core import comms_features

logger = logging.getLogger(__name__)
FIELD = "acknowledgement"
ACCEPT, REFUSE = "accept", "refuse"
DECISIONS = {ACCEPT: "completed", REFUSE: "declined"}
STATES = {ACCEPT: "accepted", REFUSE: "refused"}
# Whether the person was told in the app: an offer starts NOT_TOLD and becomes TOLD once its notice is written. An offer
# kept before this was recorded carries neither, and reads as told.
NOT_TOLD, TOLD = "not_told", "told"


class Refused(Exception):
    def __init__(self, status: int, code: str, message: str, **extra: Any):
        super().__init__(message)
        self.status, self.code, self.message, self.extra = status, code, message, extra
        # A second offer that sent a missed notice says so to the route, which audits it as telling them, with the
        # version offered as its own fresh read found it; neither is ever shown.
        self.told_now = False
        self.offered_version: Optional[int] = None

    def detail(self) -> Dict[str, Any]:
        return {"code": self.code, "message": self.message, **self.extra}


def enabled() -> bool:
    """Its own switch, and the stored agreement text switch (core/agreement_texts, AI_FEATURES=agreement_explanation):
    with that off no text can be stored or read, so nothing could ever be offered, and the feature reads as off."""
    from core import agreement_texts as texts
    return comms_features.enabled(comms_features.ACKNOWLEDGEMENT_RECEIPTS) and texts.enabled()


async def _adult(db, request: Dict[str, Any]) -> bool:
    """The person it is about, read again now (an age read when the request was made can be stale): the recipient
    rules' reading of their account, and the stricter of that and a named student profile's, as requests are made."""
    from core.minor_communication import _stricter, account_minor_status
    from core.minor_safety import minor_status_for_student
    status = await account_minor_status(db, barn_id=request["barn_id"], user_id=str(request["subject_user_id"]))
    if request.get("subject_student_profile_id"):
        student = await db.student_profiles.find_one(
            {"id": request["subject_student_profile_id"], "barn_id": request["barn_id"]}, {"_id": 0})
        status = _stricter(status, minor_status_for_student(student)) if student else "unknown"
    return status == "adult" and request.get("minor_status") == "adult"


async def _role_here(db, request: Dict[str, Any]) -> Optional[str]:
    """The person's role in the request's own barn, as the barn switcher reads it (core/active_barn.barns_for): their
    home role there, or an active facility membership's. None when they aren't a member of that barn, or their account
    isn't current (suspended, ended, pending or rejected) or its email isn't verified where that is enforced, so they
    couldn't sign in to answer it. A row with no barn stored is read in the barn it signs in to
    (core/tenancy.resolve_barn_id, as get_current_user reads it)."""
    from core.account_memberships import principal_is_current
    from core.active_barn import barns_for
    from core.config import user_verification_ok
    from core.tenancy import resolve_barn_id
    subject = await db.users.find_one({"id": request["subject_user_id"]}, {"_id": 0, "password_hash": 0})
    # Sign-in also needs a verified email where that is enforced (core/auth.get_current_user; the lead, #2002).
    if not principal_is_current(subject) or not user_verification_ok(subject):
        return None
    # strict: a membership store that can't be read is a failed read (the worded 503), never "not a member" (review 10).
    for entry in await barns_for(db, {**subject, "barn_id": resolve_barn_id(subject)}, strict=True):
        if entry.get("barn_id") == request["barn_id"]:
            return entry.get("role")
    return None


GUARDIAN = ("guardian_acknowledgement_not_available",
            "A minor's acknowledgement is given by a guardian, which can't be offered in the app yet.")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def summary(row: Dict[str, Any], *, management: bool = False) -> Optional[Dict[str, Any]]:
    """Where an offered acknowledgement stands, for a list: offered, accepted or refused, and its version. None when it
    was never offered. For management, an offer not yet answered also says whether the person was told in the app."""
    ack = row.get(FIELD) or {}
    offered = ack.get("offered")
    if not offered:
        return None
    receipt = ack.get("receipt")
    out = {"state": STATES[receipt["decision"]] if receipt else "offered", "version": offered.get("version")}
    if management and not receipt:
        out["told"] = offered.get("notice") != NOT_TOLD
    return out


async def offer(db, *, collection: str, request: Dict[str, Any], user: Dict[str, Any],
                reader_roles: Iterable[str], template: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Pin the template's newest stored text to this in-house acknowledgement request and offer it in the app, to an
    adult whose account opens My Documents (``reader_roles``), where it is read and answered. Offering issues the
    request (it is marked sent and the person told), so a fresh offer waits on template approval as sending does
    (core/template_approvals, COMMS_FEATURES=approved_template_issuance; ``template`` is the request's own). An offer
    already made answers "already offered" first, whatever that switch says, and before the person's age and role are
    read again: those decide a fresh offer. An offer recorded as not told is told then, if they can still answer it
    (lead's review of #1950); one kept before that was recorded reads as told."""
    from core import agreement_texts as texts
    from core.document_workflows import WORKFLOW_IN_HOUSE_ACKNOWLEDGEMENT
    if request.get("workflow_kind") != WORKFLOW_IN_HOUSE_ACKNOWLEDGEMENT:
        raise Refused(422, "not_an_acknowledgement", "Only an in-app acknowledgement can be offered in the app.")
    if (request.get(FIELD) or {}).get("offered"):
        await _already_offered(db, collection, request, reader_roles)
    if not request.get("subject_user_id"):
        raise Refused(422, "acknowledgement_account_required",
                      "The person this is about needs an EquineSync account to answer it in the app.")
    cannot = await _cannot_answer(db, request, reader_roles, telling=False)
    if cannot:
        raise cannot
    from core import template_approvals
    blocked = template_approvals.refusal(template, refused=template_approvals.OFFER)
    if blocked:
        raise Refused(409, blocked["code"], blocked["message"], dependency=blocked["dependency"])
    try:
        latest = await texts.latest(db, barn_id=request["barn_id"], template_id=str(request.get("template_id") or ""))
    except texts.AgreementTextError:
        raise Refused(409, "agreement_text_integrity_failed",
                      "The stored text of this acknowledgement fails its check, so it can't be offered.")
    if not latest:
        raise Refused(422, "acknowledgement_text_required", "Store this acknowledgement's text before offering it.")
    now = _now()
    offered = {"version_id": latest["id"], "version": latest["version"], "sha256": latest["sha256"],
               "template_id": latest["template_id"], "by": user.get("id"), "at": now, "notice": NOT_TOLD}
    changed = await db[collection].update_one(
        {"id": request["id"], "barn_id": request["barn_id"], f"{FIELD}.offered": {"$exists": False},
         "workflow_kind": WORKFLOW_IN_HOUSE_ACKNOWLEDGEMENT},
        {"$set": {f"{FIELD}.offered": offered, "status": "sent", "local_status": "sent", "updated_at": now}})
    if not changed.matched_count:
        await _already_offered(db, collection, request, reader_roles)
    await _tell_if_possible(db, collection, request=request, now=now)
    return offered


async def _cannot_answer(db, request: Dict[str, Any], reader_roles: Iterable[str],
                         telling: bool = True) -> Optional[Refused]:
    """Why the person can't answer it in the app now (read again: a minor's acknowledgement is a guardian's, and they
    must open My Documents in the request's barn), or None. Worded for offering it, or for telling them again. A read
    that fails is raised as a worded 503 (the lead's review of #1962): nothing is written and nobody is told, and the
    press can be tried again."""
    try:
        adult = await _adult(db, request)
        role_here = await _role_here(db, request) if adult else None
    except PyMongoError as failure:   # a read that failed; anything else is a fault, and is left to be seen as one
        logger.warning("acknowledgement reader for request %s not checked: %s", request.get("id"), type(failure).__name__)
        raise Refused(503, "acknowledgement_not_checked",
                      "Whether they can answer it in the app couldn't be checked just now, so they weren't told. Try again."
                      if telling else
                      "Whether they can answer it in the app couldn't be checked just now. Nothing changed. Try again.")
    if not adult:
        if telling:
            return Refused(422, GUARDIAN[0], "This person now reads as a minor, whose acknowledgement is given by a "
                                             "guardian, so they can't be told about it in the app.")
        return Refused(422, *GUARDIAN)
    if role_here not in set(reader_roles):
        return Refused(422, "acknowledgement_reader_not_available",
                       "This person can't open My Documents in this barn, where it's read and answered, so they can't be "
                       + ("told about it in the app." if telling else "offered it in the app."))
    return None


async def _already_offered(db, collection: str, request: Dict[str, Any], reader_roles: Iterable[str]) -> None:
    """Refuse a second offer. An earlier offer whose notice couldn't be written (it still stands) is told now, dated now,
    while it is unanswered as the row reads now (never a caller's older read). The notice's id is fixed, so this never
    tells twice. An answer already written stops it; one written in the moment between this read and the notice's own
    write can still leave a "read and respond" notice beside the answer; following it, My Documents shows the answer.
    """
    current = await db[collection].find_one({"id": request["id"], "barn_id": request["barn_id"]}, {"_id": 0, FIELD: 1})
    earlier = (current or {}).get(FIELD) or {}
    # Only someone who can still answer it is told (review 2 of the follow-up): never a person who now reads as a minor
    # or has left the barn.
    told_now = False
    # Once told, nothing about them is read (review 9): the answer is "already offered" even while that read fails.
    if (earlier.get("offered") and not earlier.get("receipt") and earlier["offered"].get("notice") == NOT_TOLD
            and not await _cannot_answer(db, request, reader_roles, telling=False)):
        told_now = await _tell_if_possible(db, collection, request=request, now=_now())
    refused = Refused(409, "acknowledgement_already_offered", "This acknowledgement has already been offered.")
    refused.told_now = told_now
    refused.offered_version = (earlier.get("offered") or {}).get("version")
    raise refused


async def _tell_if_possible(db, collection: str, *, request: Dict[str, Any], now: str) -> bool:
    """The offer is written first and stands. A notice that can't be written is logged (by class, never its text), the
    offer stays "not told" for management to see, and it is told on the next try (:func:`retell`, or a second offer),
    never turning a written offer into "it couldn't be offered". Whether this call moved it to told."""
    try:
        told = await _tell(db, request=request, user_id=str(request["subject_user_id"]), now=now)
    except Exception as failure:  # noqa: BLE001 - the offer itself is written; only the bell waits
        logger.warning("acknowledgement notice for request %s not written: %s", request.get("id"), type(failure).__name__)
        return False
    return await _mark_told(db, collection, request) if told else False


async def _mark_told(db, collection: str, request: Dict[str, Any]) -> bool:
    """Records that the notice is written, once: True only for the call that moved it from "not told" to "told" (so two
    presses at once audit one telling). If this write fails, the offer still reads "not told": telling again is safe,
    since the notice is written once."""
    try:
        changed = await db[collection].update_one(
            {"id": request["id"], "barn_id": request["barn_id"], f"{FIELD}.offered.notice": NOT_TOLD},
            {"$set": {f"{FIELD}.offered.notice": TOLD}})
    except Exception as failure:  # noqa: BLE001 - the notice itself is written
        logger.warning("acknowledgement notice for request %s not recorded as told: %s", request.get("id"),
                       type(failure).__name__)
        return False
    return changed.modified_count == 1


async def retell(db, *, collection: str, request: Dict[str, Any],
                 reader_roles: Iterable[str]) -> Tuple[Dict[str, Any], bool]:
    """Management tells the person again, in the app, about an acknowledgement offered and not yet answered (as the row
    reads now), if they can still answer it. The notice's id is fixed, so they are never told twice. Returns where it
    stands, and whether this call told them (False once already told: nothing changed)."""
    current = await db[collection].find_one({"id": request["id"], "barn_id": request["barn_id"]}, {"_id": 0})
    ack = (current or {}).get(FIELD) or {}
    if not ack.get("offered"):
        raise Refused(409, "acknowledgement_not_offered", "This acknowledgement hasn't been offered in the app.")
    if ack.get("receipt"):
        raise Refused(409, "acknowledgement_already_decided",
                      "They've already responded to this acknowledgement, so there's nothing to tell them.")
    stands = {"state": "offered", "version": ack["offered"].get("version"), "told": True}
    if ack["offered"].get("notice") != NOT_TOLD:
        return stands, False
    cannot = await _cannot_answer(db, current, reader_roles, telling=True)
    if cannot:
        raise cannot
    try:
        told = await _tell(db, request=current, user_id=str(current["subject_user_id"]), now=_now())
    except Exception as failure:  # noqa: BLE001 - said to management, who can try again
        logger.warning("acknowledgement notice for request %s not written: %s", request.get("id"), type(failure).__name__)
        raise Refused(503, "acknowledgement_notice_not_written",
                      "They couldn't be told in the app just now. Nothing else changed. Try again.")
    if not told:
        raise Refused(409, "acknowledgement_notice_held",
                      "They weren't told in the app themselves: the messaging rules for minors kept the notice from them.")
    if await _mark_told(db, collection, current):
        return stands, True
    # Not recorded by this call: told already by another press at once, or the record failed (CodeRabbit on #1962).
    # The notice is written once, so a retry is safe.
    unrecorded = Refused(503, "acknowledgement_told_not_recorded",
                         "They were told in the app, but that couldn't be recorded. Try again.")
    try:
        now = await db[collection].find_one({"id": request["id"], "barn_id": request["barn_id"]}, {"_id": 0, FIELD: 1})
    except Exception:  # noqa: BLE001 - said, never taken as told
        raise unrecorded
    if (((now or {}).get(FIELD) or {}).get("offered") or {}).get("notice") == TOLD:
        return stands, False
    raise unrecorded


async def _tell(db, *, request: Dict[str, Any], user_id: str, now: str) -> bool:
    """One in-app notice (bell only) to the person it is about, never twice for one request. Whether it reached them:
    a notice the minor-communication rules hold, or send to guardians only (core/in_app_notices.outcome), did not."""
    from core import in_app_notices
    notice_id = "ntf_" + hashlib.sha256(f"{request['id']}|acknowledgement_offered|{user_id}".encode()).hexdigest()[:32]
    title = str(request.get("display_name") or "Acknowledgement")
    written = await in_app_notices.update_one(db, {"id": notice_id}, {"$setOnInsert": {
        "id": notice_id, "user_id": user_id, "event_id": request["id"],
        "event_type": "document_request.acknowledgement_offered", "category": "account",
        "title": f"{title}: read and respond"[:200],
        "summary": "Read it in My Documents, then accept or refuse it there. Accepting isn't a legal signature.",
        "link": "/owner-documents", "barn_id": request["barn_id"], "task_id": None, "subject_horse_ids": [],
        "occurred_at": now, "read_at": None, "created_at": now}}, upsert=True)
    return in_app_notices.outcome(written) is None


def report_fields(row: Dict[str, Any]) -> Dict[str, Any]:
    """For the Compliance export (lead's review of #1950): where an acknowledgement offered in the app stands and its
    version, as Forms & Signatures says it. Never who offered or answered, how, or the hashes."""
    stands = summary(row)
    return {"acknowledgement_state": stands["state"], "acknowledgement_version": stands["version"]} if stands else {}


async def _offered_text(db, *, request: Dict[str, Any], user_id: str) -> Dict[str, Any]:
    from core import agreement_texts as texts
    offered = (request.get(FIELD) or {}).get("offered")
    if not offered or not user_id or str(request.get("subject_user_id") or "") != user_id:
        raise Refused(404, "not_offered_to_you", "This acknowledgement hasn't been offered to you.")
    failed = Refused(409, "agreement_text_integrity_failed",
                     "The stored text of this acknowledgement fails its check, so it can't be shown.")
    try:
        row = await texts.get(db, barn_id=request["barn_id"], version_id=str(offered["version_id"]))
    except texts.AgreementTextError:
        raise failed
    if not row or row.get("sha256") != offered["sha256"]:
        raise failed
    return row


def _public(receipt: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    if not receipt:
        return None
    return {k: receipt.get(k) for k in ("decision", "version", "sha256", "at", "signature_scope",
                                        "legal_signature_status")}


async def read(db, *, request: Dict[str, Any], user_id: str) -> Dict[str, Any]:
    """The exact text offered to this person, checked against its hash, and their receipt if they have decided."""
    row = await _offered_text(db, request=request, user_id=user_id)
    ack = request.get(FIELD) or {}
    return {"request_id": request["id"], "title": str(request.get("display_name") or "Acknowledgement"),
            "version_id": row["id"], "version": row["version"], "sha256": row["sha256"], "text": row["text"],
            "offered_at": ack["offered"].get("at"), "receipt": _public(ack.get("receipt"))}


async def decide(db, *, collection: str, request: Dict[str, Any], user: Dict[str, Any], decision: str,
                 version_id: str, sha256: str) -> Dict[str, Any]:
    """Accept or refuse the text offered, naming the version and hash read. One receipt per request, written once."""
    user_id = str(user.get("id") or "")
    row = await _offered_text(db, request=request, user_id=user_id)
    if decision not in DECISIONS:
        raise Refused(422, "acknowledgement_decision_invalid", "Accept or refuse this acknowledgement.")
    if not await _adult(db, request):
        raise Refused(422, *GUARDIAN)
    if (version_id, sha256) != (row["id"], row["sha256"]):
        raise Refused(409, "acknowledgement_text_changed",
                      "This isn't the text you were offered. Read the acknowledgement again, then respond.")
    now = _now()
    receipt = {"decision": decision, "version_id": row["id"], "version": row["version"], "sha256": row["sha256"],
               "by": user_id, "by_name": user.get("full_name"), "at": now,
               "signature_scope": "local_acknowledgement_only", "legal_signature_status": "not_legal_signature"}
    status = DECISIONS[decision]
    changed = await db[collection].update_one(
        {"id": request["id"], "barn_id": request["barn_id"], f"{FIELD}.offered.version_id": row["id"],
         f"{FIELD}.receipt": {"$exists": False}},
        {"$set": {f"{FIELD}.receipt": receipt, "status": status, "local_status": status, "updated_at": now}})
    if not changed.matched_count:
        raise Refused(409, "acknowledgement_already_decided", "You've already responded to this acknowledgement.")
    return {"request_id": request["id"], "status": status, "receipt": _public(receipt)}
