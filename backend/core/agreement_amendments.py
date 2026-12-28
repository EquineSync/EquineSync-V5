"""FF-30-R009 PR A (COMMS_FEATURES=agreement_amendments): a signed agreement changes only through an amendment.

A signed agreement is a ``document_requests`` row whose ``local_status`` is ``completed``, with the stored text version
it was sent with recorded at send (``docusign_send.sent.text``, core/docusign_envelopes.py). Its amendments are kept
apart, in ``agreement_amendments``, as one core/agreement_lifecycle record per signed request: the text signed is its
agreed version 1, and each proposal is a later version, so the founder's QR-103 rules hold as built there.

* Barn management (DOCUMENT_MANAGER_ROLES, as send checks) proposes: the template's newest stored text, the date it
  would take effect (today or later) and ``effects``, a plain statement of what changes for the signer.
* The signer decides, against the exact terms they were shown (``terms_hash``: the signed text and the proposed one,
  each by id and sha256, the date and the stored effects), before the effective date. They are checked again when they
  decide: an account that now needs a guardian is refused, and staff send a fresh agreement. A pending, declined or
  withdrawn proposal never touches the signed request. One proposal waits at a time.
* An approval makes a new **draft** request for signature from the same template, linked by ``amends_request_id``
  and naming the original request of its chain. The decision is not the signature: staff send the draft through the
  send route and every gate it applies, and send refuses it unless it carries the text approved. Once it is signed, the
  amendment takes effect on the later of its date and the signature (``effective_from_actual``), never earlier. With
  signed copies being checked, it waits until the copy it rests on is verified, as a lease does.
* An amended agreement is amended again only through its newest signed request: a proposal or decision on an older
  one is refused as stale.
* Nothing here is read by billing, invoices or finance (pinned by tests): only signed requests are ever in force.

A minor's agreement (PR C2b, the lead's option A on #1701, 7724088463) went to every verified guardian, one copy each,
and the first counted signature completed it (core/guardian_envelopes.py). Its change is decided the same way: by every
guardian send would use today, each passing the guardian guard alone, never the minor, worked out again whenever it is
read or decided (deciders); the first decision counts, either way. The age, guard and role checks run when it is
proposed and again before a decision is saved, so nothing is offered that can't become a draft. Its signed text, its
signing day and its consent are read from the counted copy (guardian_consent), and each deciding guardian is told.

A fixed-term boarding or lease agreement is refused (its draft would not carry the term), and so is a proposal by the
agreement's own signer, or by a manager who is one of a minor's deciding guardians: another manager proposes. So is one
nobody could approve: My Documents opens only for an owner, parent or rider of the request's barn with a current
account (signer_can_open; the lead's review of #2002). The routes answer 404 unless both this switch and
signature sending are on (routes/agreement_amendments.py), since an amendment takes effect only through a signed
request; then nothing is sent or written.
"""
from __future__ import annotations

import asyncio
import difflib
import hashlib
import os
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import quote

import logging

from fastapi import HTTPException
from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError, PyMongoError

from core import agreement_lifecycle as al
from core import agreement_texts as texts
from core import comms_features
from core.document_workflows import DOCUMENT_REQUESTS_COLLECTION

logger = logging.getLogger(__name__)

COLLECTION = "agreement_amendments"
EFFECTS_MAX = 2000
EFFECTS_LINES_MAX = 100   # lines of "what changes", blank ones included (the lead's review of #2012, point 6)
CHANGED_LINES_MAX = 400
# Comparing line by line costs up to the product of the two texts' line counts; past this the texts are shown whole,
# with no changed lines, so a long repetitive text can't hold the request.
DIFF_CELLS_MAX = 1_000_000
SIGNED = "completed"
ATTENTION = "provider_attention"   # DocuSign reported a status this app doesn't know; the envelope exists
LAPSED = frozenset({"voided", "declined", "expired"})   # an approved amendment whose draft ends unsigned lapses
LAPSED_VERSION = "lapsed"
# Who approved the change a draft carries, recorded on the draft (amendment.decided_by), so send never infers it from
# the roles copied from the agreement it amends (CodeRabbit on #2095).
DECIDED_BY_GUARDIANS, DECIDED_BY_SIGNER = "guardians", "signer"
# Copied from the signed request to the new draft: what it is and who signs it. Lease and boarding-term links are not
# copied, so a draft never starts a lease or answers a paperwork review before it is itself signed.
CARRIED = ("barn_id", "template_id", "document_type", "display_name", "workflow_kind", "provider", "subject_user_id",
           "subject_student_profile_id", "minor_status", "signer_roles", "required_signer_user_ids",
           "required_signer_count", "launch_behavior", "guardian_guard_workflow", "guardian_guard_scope_reference",
           "guardian_guard_policy_version",
           # #1588: the emergency vet authorization's horse, and the period its form was requested in (never the
           # horse's period now), so the signed amendment counts for that horse until its owners change
           # (core/emergency_vet_form).
           "authorization_horse_id", "owner_period")

_indexed: set = set()


def enabled() -> bool:
    """On only with signature sending (docusign_envelopes.enabled()): an amendment takes effect only through a signed
    request (lead, #1701 comment 7708779271)."""
    from core import docusign_envelopes as envelopes
    return comms_features.enabled(comms_features.AGREEMENT_AMENDMENTS) and envelopes.enabled()


def switched_on() -> None:
    """The routes' first dependency (server.py mounts it ahead of the facility gate): off, they are not found before
    anything is read."""
    if not enabled():
        raise HTTPException(404, "Not Found")


def _check_terms(terms: Dict[str, Any]) -> Optional[str]:
    effects = terms.get("effects")
    if not isinstance(effects, str) or not effects.strip() or len(effects) > EFFECTS_MAX:
        return f"Say what changes for the signer, in 1 to {EFFECTS_MAX} characters."
    # What is typed is what prints (the lead's review of #2009): a NUL drops the rest of the line, and a soft hyphen or
    # a zero-width character can hide the signing marker. Line breaks and tabs are kept.
    import unicodedata
    if any(unicodedata.category(ch) in ("Cc", "Cf") and ch not in "\n\r\t" for ch in effects):
        return "What changes can't contain control characters or invisible formatting. Type it again as plain text."
    if len(effects.splitlines()) > EFFECTS_LINES_MAX:
        return f"Say what changes in at most {EFFECTS_LINES_MAX} lines."
    # The envelope's cover page prints it (docusign_envelopes.amendment_cover), and send refuses the marker DocuSign
    # anchors its tabs on: refused here, before the signer approves a change that could never be sent.
    from core.docusign_envelopes import ANCHOR_PREFIX
    if ANCHOR_PREFIX in effects.lower():
        return f"What changes can't contain '{ANCHOR_PREFIX}', which signing reserves."
    return None


# What a decision binds to (al.terms_hash covers the terms, the number and the date): the text signed and the text
# proposed, each by id and sha256, and the effects as stored, so what is shown, stored and hashed is one string.
SUBJECT = al.Subject(kind="document_request",
                     terms_keys=("before_text_version_id", "before_text_sha256", "text_version_id", "text_version",
                                 "text_sha256", "effects"),
                     pause_effect_keys=(), continuation_terms_keys=(), validate_terms=_check_terms)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _tidy_effects(effects: Any) -> Any:
    """What changes as stored: line endings as one newline, a run of blank lines kept to one (1,900 of them made a
    43-page cover, the lead's review of #2012, point 6), and no blank lines or spaces around it."""
    if not isinstance(effects, str):
        return effects
    import re
    one = effects.replace("\r\n", "\n").replace("\r", "\n")
    return re.sub(r"\n(?:[ \t]*\n){2,}", "\n\n", one).strip()


def barn_side(barn_id: str) -> str:
    """The barn's side of an agreement: any of its management proposes and withdraws for it."""
    return f"barn:{barn_id}"


def signed_text(request: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """The stored text version a request was sent with, as recorded at send; None when none was recorded."""
    text = (((request.get("docusign_send") or {}).get("sent") or {}).get("text")) or {}
    version = text.get("version")
    if isinstance(text.get("version_id"), str) and isinstance(text.get("sha256"), str) \
            and isinstance(version, int) and not isinstance(version, bool):
        return text
    return None


def _utc_day(value: Any) -> Optional[str]:
    try:
        when = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return (when if when.tzinfo else when.replace(tzinfo=timezone.utc)).astimezone(timezone.utc).date().isoformat()


# An adult's agreement whose signer now reads as a minor: they sign only through a guardian, who never agreed to it.
MINOR_REFUSED = ("This agreement's signer now reads as a minor, who signs only through a guardian, so it can't be "
                 "amended through them. Send a new agreement instead.")
TERM_REFUSED = ("This agreement carries a fixed boarding term or a lease, which an amendment can't carry yet. "
                "Send a new agreement instead.")
NO_TEXT_RECORD = "This agreement has no record of the text it was signed with, so it can't be amended."
CONSENT_NOT_COUNTED = ("A guardian's signature on this agreement hasn't been counted yet, so it can't be amended. "
                       "Try again once it has.")
NO_SIGNER = "This agreement names no signer, so it can't be amended. Send a new agreement instead."
# FF-30-R006, with signed copies being checked: an agreement whose own copy isn't verified, and a signed change whose
# copy isn't (_unverified). Failed and mismatched are final, so only those two are staff's to end.
COPY_BEING_CHECKED = ("This agreement's signed copy hasn't been checked yet, so it can't be amended. Try again once it "
                      "has.")
COPY_NOT_CHECKED = ("This agreement's signed copy could not be checked, so it can't be amended. Ask EquineSync "
                    "support.")
CHANGE_BEING_CHECKED = ("An approved amendment of this agreement is signed, and its signed copy is still being "
                        "checked. Propose again once that's done.")
CHANGE_NOT_CHECKED = ("An approved amendment of this agreement is signed, but its signed copy could not be checked. "
                      "Void its draft to propose again, or ask EquineSync support.")
DRAFT_BEING_CHECKED = ("This draft is signed, and its signed copy is still being checked, so it isn't voided here. Try "
                       "again shortly.")
# The void of a change that another one rests on (_require_none_rests_on), whether or not copies are being checked.
FURTHER_CHANGE_OPEN = ("Another change to this one is waiting to be signed, so it isn't voided here. Void that change's "
                       "draft first.")
FURTHER_CHANGE_PROPOSED = ("Another change to this one is waiting for a decision, so it isn't voided here. Withdraw that "
                           "change first.")
# What a signer reads when they approve a change to an agreement that was voided: their screen's own words for a decision
# that wasn't saved.
DECISION_NOT_SAVED = "Your decision couldn't be saved. Try again."


def by_guardians(request: Dict[str, Any]) -> bool:
    """A minor's agreement: one signed through its verified guardians' copies (core/guardian_envelopes.py), never by
    the minor. Read from how it was made (its signers, its age then, its copies), not from today's age: an adult's
    agreement whose signer now needs a guardian is refused instead, and so is a minor's whose student now reads as an
    adult (the lead's option A, #1701 comment 7724088463)."""
    from core import guardian_envelopes as fanout
    from core.minor_safety import requires_guardian
    # A stored age only: requires_guardian reads a missing one as a possible minor, and a row with none (made before ages
    # were stored) is read as an adult's, whose signer's age today is then checked (_needs_guardian_today).
    stored_minor = request.get("minor_status") is not None and requires_guardian(request.get("minor_status"))
    return bool(request.get(fanout.FANOUT_FIELD) or request.get(fanout.CONSENT_FIELD)) \
        or "guardian" in (request.get("signer_roles") or []) or stored_minor \
        or (request.get("amendment") or {}).get("decided_by") == DECIDED_BY_GUARDIANS


def _consent(request: Dict[str, Any]) -> Dict[str, Any]:
    """The guardian signature that counted for a minor's agreement (guardian_envelopes.settle), or {}."""
    from core import guardian_envelopes as fanout
    consent = request.get(fanout.CONSENT_FIELD)
    return consent if isinstance(consent, dict) and consent.get("row_id") else {}


def _require_amendable(request: Dict[str, Any]) -> None:
    if request.get("guardian_envelope_of"):
        raise HTTPException(422, "Amend the agreement itself, not a guardian's copy.")
    if request.get("local_status") != SIGNED:
        raise HTTPException(409, "Only a signed agreement can be amended.")
    if by_guardians(request):
        # With signed copies on, it reads completed before a guardian's signature counts (the lead's point 3).
        if not _consent(request):
            raise HTTPException(409, CONSENT_NOT_COUNTED)
    elif not request.get("subject_user_id"):
        raise HTTPException(422, NO_SIGNER)
    # Its draft would not carry the term (CARRIED), so it would never start the lease or answer the boarding review.
    if request.get("boarding_term") is not None or request.get("leasee_grant_id"):
        raise HTTPException(422, TERM_REFUSED)


async def _unverified(db, request: Dict[str, Any]) -> Optional[str]:
    """With signed copies being checked: where the copy this signed request rests on stands while it isn't verified,
    "checking" or "not_checked" (it failed its check or doesn't match, and is never checked again), as the lists say
    it (signed_copy_readers). None when it is verified, or copies aren't being checked."""
    from core import docusign_signed_copies as copies
    from core import signed_copy_readers as readers
    if await copies.rests_on_verified_copy(db, request):
        return None
    ended = await copies.copy_state(db, request) in (copies.FAILED, copies.MISMATCH)
    return readers.NOT_CHECKED if ended else readers.CHECKING


async def _copy_stands(db, request: Dict[str, Any]) -> Optional[str]:
    """For a signed request: where the signed copy it rests on stands (_unverified). A minor's with no guardian's
    signature counted yet: what the lists say of its guardians' copies together (signed_copy_readers.standing)."""
    from core import docusign_signed_copies as copies
    from core import signed_copy_readers as readers
    if not by_guardians(request) or _consent(request):
        return await _unverified(db, request)
    if not copies.enabled():
        return None
    return ((await readers.standing(db, [request])).get(request["id"]) or {}).get("status")


async def not_in_effect(db, requests: List[Dict[str, Any]]) -> Dict[str, Optional[str]]:
    """The signed changes among ``requests`` that aren't in effect because the signed copy each rests on isn't verified
    (FF-30-R006), for every reader that asks: {request id: where that copy stands (_copy_stands)}. One already in effect
    stays so and isn't here. Empty while copies aren't being checked."""
    from core import docusign_signed_copies as copies
    out: Dict[str, Optional[str]] = {}
    if not copies.enabled():
        return out
    for row in requests:
        if not row.get("amends_request_id") or row.get("guardian_envelope_of") or row.get("local_status") != SIGNED \
                or await copies.rests_on_verified_copy(db, row):
            continue
        in_effect = await db[COLLECTION].find_one(
            {"barn_id": row["barn_id"], "subject_id": row["amends_request_id"],
             "versions": {"$elemMatch": {"new_request_id": row["id"],
                                         "effective_from_actual": {"$nin": [None, ""]}}}}, {"_id": 1})
        if not in_effect:
            out[row["id"]] = await _copy_stands(db, row)
    return out


async def _require_verified_copy(db, request: Dict[str, Any]) -> None:
    """An agreement is amended only once its own signed copy is verified (FF-30-R006): until then it isn't known to be
    what was sent."""
    from core import signed_copy_readers as readers
    held = await _unverified(db, request)
    if held:
        raise HTTPException(409, COPY_NOT_CHECKED if held == readers.NOT_CHECKED else COPY_BEING_CHECKED)


async def signed_text_of(db, request: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """The stored text version a request was signed on: its own send record, or for a minor's agreement the counted
    guardian copy's, since each copy records what it was sent with and the request itself never carries an envelope
    (the lead's point 1). None when none is on record."""
    if not by_guardians(request):
        return signed_text(request)
    from core import guardian_envelopes as fanout
    row_id = _consent(request).get("row_id")
    if not row_id:
        return None
    copy = await db[DOCUMENT_REQUESTS_COLLECTION].find_one(
        {"id": row_id, "barn_id": request["barn_id"], fanout.PARENT_FIELD: request["id"]},
        {"_id": 0, "docusign_send": 1})
    return signed_text(copy or {})


async def _require_signed_text(db, request: Dict[str, Any]) -> Dict[str, Any]:
    signed = await signed_text_of(db, request)
    if not signed:
        raise HTTPException(409, NO_TEXT_RECORD)
    return signed


def utc_today() -> str:
    """The day amendment dates are read against: the UTC day (core/agreement_lifecycle._today)."""
    return al._today(None)


# True whatever the reason (a role My Documents doesn't open for, no membership here, or an account that can't sign in),
# and never says which: "send a new agreement" can't be followed for an account that can't sign in either (#2002).
SIGNER_CANT_OPEN = "The signer can't open My Documents in this barn, so a change can't be proposed to them here."
SIGNER_NOT_CHECKED = ("Whether the signer can open My Documents in this barn can't be checked just now, so a change "
                      "can't be proposed. Try again shortly.")


async def _opens_my_documents(db, request: Dict[str, Any], user_id: str) -> bool:
    """Whether this person can open My Documents in the request's barn now: a current account whose role there (home
    or an active membership, as the barn switcher reads it) is one My Documents opens for (the lead's review of #2002).
    A read that fails raises, never answering "not a member"."""
    from core.acknowledgement_receipts import _role_here   # the reader check acknowledgement offers use
    from routes.document_signatures import OWNER_DOCUMENT_ROLES   # the roles My Documents opens for
    return await _role_here(db, {**request, "subject_user_id": user_id}) in OWNER_DOCUMENT_ROLES


async def _signs_in_here(db, request: Dict[str, Any], user_id: str) -> bool:
    """Whether this person could sign in to the request's barn now to answer: a current account (not suspended, ended,
    pending or rejected, its email verified where that is enforced) with any role there, home or an active
    membership. A guardian decides as the student's parent whatever that role is (Q2), but only while they can sign in
    to answer (CodeRabbit on #2095). A read that fails raises."""
    from core.acknowledgement_receipts import _role_here
    return await _role_here(db, {**request, "subject_user_id": user_id}) is not None


async def signer_can_open(db, request: Dict[str, Any]) -> bool:
    """Whether whoever decides can open My Documents in the request's barn now, where a change waits for them: the
    signer, or for a minor's agreement any verified guardian (each opens it as the student's parent, Q2)."""
    if by_guardians(request):
        try:
            return bool((await deciders(db, request))["deciders"])
        except HTTPException:
            return False
    return await _opens_my_documents(db, request, str(request.get("subject_user_id") or ""))


GUARDIAN_NOT_ADULT = ("The student now reads as an adult, so a change can't be made through their guardians. Send a "
                      "new agreement instead.")
GUARDIAN_NOT_ADULT_AT_DECISION = ("This change can't be decided here any more: the student now reads as an adult. The "
                                  "barn will send a fresh agreement instead.")
NO_DECIDER = ("None of the student's guardians can decide a change here now: none passes the guardian check with an "
              "account that can sign in to this barn.")
DECIDER_PROPOSES = "You're one of this student's guardians, so another manager proposes its changes."


async def _student_today(db, request: Dict[str, Any]) -> Tuple[Optional[Dict[str, Any]], str]:
    """The student and their age as request create reads them today (routes/document_signatures._document_subject_age):
    the named student profile, never loosened by any account it names (the stricter of the two), else the subject
    account's own reading; unknown with neither."""
    from core.minor_communication import _stricter, account_minor_status
    from core.minor_safety import MINOR_STATUS_UNKNOWN, minor_status_for_student
    from routes.document_signatures import _student_account_ids
    profile_id = request.get("subject_student_profile_id")
    if profile_id:
        student = await db.student_profiles.find_one({"id": profile_id, "barn_id": request["barn_id"]}, {"_id": 0})
        if not student:
            raise HTTPException(404, "Student profile not found")
        status = minor_status_for_student(student)
        for account_id in sorted(_student_account_ids(student)):
            status = _stricter(status, await account_minor_status(db, barn_id=request["barn_id"], user_id=account_id))
        return student, status
    subject = request.get("subject_user_id")
    if not subject:
        return None, MINOR_STATUS_UNKNOWN
    return None, await account_minor_status(db, barn_id=request["barn_id"], user_id=str(subject))


async def deciders(db, request: Dict[str, Any], *, deciding: bool = False) -> Dict[str, List[str]]:
    """Who decides a change to a minor's agreement, worked out now, never from the stored acceptors (the lead's option
    A): every guardian send would use today (guardian_envelopes.verified_guardians: the student's active links and
    those the request names, each passing the guard alone, never the minor). Each decides as the student's parent,
    whatever else their role in this barn (the owner's answer to Q2 on #1701, 7804555541: "Guardians and parents should
    be one in the same"); My Documents opens for them on the change that waits for them. Each decides only while they
    can sign in to this barn to answer (_signs_in_here: a current account, any role there). ``verified`` is everyone
    the guard accepts, so a manager among them never proposes.

    Refused as request create refuses: a student who now reads as an adult (the barn sends a fresh agreement), unknown
    age with no student profile, or a missing profile."""
    from core import guardian_envelopes as fanout
    from core.minor_safety import MINOR_STATUS_UNKNOWN, requires_guardian
    from routes.document_signatures import STUDENT_PROFILE_REQUIRED, SUBJECT_AGE_UNKNOWN
    student, status = await _student_today(db, request)
    if not requires_guardian(status):
        raise HTTPException(409, GUARDIAN_NOT_ADULT_AT_DECISION) if deciding else HTTPException(422, GUARDIAN_NOT_ADULT)
    if not student:
        raise HTTPException(422, SUBJECT_AGE_UNKNOWN if status == MINOR_STATUS_UNKNOWN else STUDENT_PROFILE_REQUIRED)
    # No state token: someone verified since the agreement was sent decides too, and one who has lost standing doesn't.
    found = await fanout.verified_guardians(db, doc=request, student=student, action="document_request.amendment")
    return {"verified": found["verified"],
            "deciders": [g for g in found["verified"] if await _signs_in_here(db, request, g)]}


async def _guardian_of(db, request: Dict[str, Any], user_id: str) -> bool:
    """Whether this person is one of the student's guardians at all, the guard aside: an active link, or named on the
    request, never the minor (guardian_envelopes.verified_guardians' candidates)."""
    from core import guardian_envelopes as fanout
    if not user_id:
        return False
    try:
        student, _status = await _student_today(db, request)
    except (PyMongoError, HTTPException):
        # Read again here, and as the rest of this check, failing closed: told nothing, never a 500 or another 404
        # (CodeRabbit 4971749745 on #2095).
        return False
    if not student:
        named = {str(u) for u in request.get("required_signer_user_ids") or []}
        return user_id in named - {str(request.get("subject_user_id") or "")}
    try:
        found = await fanout.verified_guardians(db, doc=request, student=student, action="document_request.amendment")
    except PyMongoError:
        return False   # who the guardians are can't be read now: told nothing
    return user_id in found["candidates"]


async def _deciders_or_none(db, request: Dict[str, Any]) -> List[str]:
    """deciders() for a read: nobody when a check would refuse, or when who decides can't be read now (the withheld
    guardians among them; the lead's review of #2095, 7823962284): My Documents never breaks over it, and the failure
    is logged."""
    try:
        return (await deciders(db, request))["deciders"]
    except HTTPException:
        return []
    except PyMongoError as error:
        logger.warning("agreement amendment: who decides a change to request %s wasn't read (%s); nobody is shown it "
                       "as waiting", request.get("id"), type(error).__name__)
        return []


async def signer_can_still_open(db, request: Dict[str, Any]) -> Optional[bool]:
    """For the staff read of a change waiting for the signer: signer_can_open, or None when that read failed."""
    try:
        return await signer_can_open(db, request)
    except PyMongoError as error:
        logger.warning("agreement amendment: whether the signer of request %s can still open My Documents wasn't read "
                       "(%s)", request.get("id"), type(error).__name__)
        return None


async def _may_propose(db, request: Dict[str, Any], user: Dict[str, Any]) -> Tuple[Dict[str, Any], List[str]]:
    """What refuses a proposal before its text, date and the record's own state are looked at; the signed text, and
    who decides: the signer, or a minor's deciding guardians, checked now so nothing is offered that can't become a
    draft (the lead's option A, correction 2). The signed copy comes last: one who
    signed this agreement, or whom the guardian guard accepts for the student, never proposes its changes, however its
    copy stands, so they are told that instead."""
    _require_amendable(request)
    signed = await _require_signed_text(db, request)
    if by_guardians(request):
        try:
            found = await deciders(db, request)
        except PyMongoError as error:
            logger.warning("agreement amendment: who decides a change to request %s wasn't read (%s); no change is "
                           "proposed", request.get("id"), type(error).__name__)
            raise HTTPException(503, SIGNER_NOT_CHECKED)
        if user.get("id") in found["verified"]:
            raise HTTPException(409, DECIDER_PROPOSES)
        if not found["deciders"]:
            raise HTTPException(422, NO_DECIDER)
        await _require_verified_copy(db, request)
        return signed, found["deciders"]
    try:
        can_open = await signer_can_open(db, request)
    except PyMongoError as error:
        logger.warning("agreement amendment: whether the signer of request %s can open My Documents wasn't read "
                       "(%s); no change is proposed", request.get("id"), type(error).__name__)
        raise HTTPException(503, SIGNER_NOT_CHECKED)
    if not can_open:
        raise HTTPException(422, SIGNER_CANT_OPEN)
    if user.get("id") == request.get("subject_user_id"):
        raise HTTPException(409, "You signed this agreement, so another manager proposes its changes.")
    if await _needs_guardian_today(db, request):
        raise HTTPException(422, MINOR_REFUSED)
    await _require_verified_copy(db, request)
    return signed, [request["subject_user_id"]]


async def proposal_refusal(db, request: Dict[str, Any], user: Dict[str, Any]) -> Optional[str]:
    """For the staff screen: why this person can't propose a change to this request, in the words a proposal would be
    refused with; None when one may be proposed."""
    try:
        await _may_propose(db, request, user)
    except HTTPException as refused:
        detail = refused.detail   # the create route's refusals carry a code with their words
        return str(detail.get("message") if isinstance(detail, dict) else detail)
    except PyMongoError as error:   # the signer's age couldn't be read: no Propose, said plainly, not a failed read
        logger.warning("agreement amendment: the minor lookup for request %s failed (%s); Propose is withheld",
                       request.get("id"), type(error).__name__)
        return ("Whether the signer is a minor can't be checked just now, so a change can't be proposed. "
                "Try again shortly.")
    return None


async def _needs_guardian_today(db, request: Dict[str, Any]) -> bool:
    """The signer's age as request create reads it today (core/minor_communication.account_minor_status), not as it
    was when the agreement was made."""
    from core.minor_communication import account_minor_status
    from core.minor_safety import requires_guardian
    return requires_guardian(await account_minor_status(db, barn_id=request["barn_id"],
                                                        user_id=str(request["subject_user_id"])))


async def _require_newest(db, request: Dict[str, Any], what: str) -> None:
    """A chain is amended only through its newest signed request: once a request amending this one is signed, a
    proposal or decision on this one is stale."""
    if await db[DOCUMENT_REQUESTS_COLLECTION].find_one(
            {"barn_id": request["barn_id"], "amends_request_id": request["id"], "local_status": SIGNED}, {"_id": 1}):
        raise HTTPException(409, f"This agreement has been amended since, and that amendment is signed, so this "
                                 f"{what} is stale. Use the newest signed agreement instead.")


async def _ensure_indexes(db) -> None:
    if db.name in _indexed:
        return
    await db[COLLECTION].create_index([("barn_id", 1), ("subject_id", 1)], unique=True,
                                      name="agreement_amendments_one_per_request")
    # A draft made by an amendment is written once, even by reads that reconcile it at the same moment: only drafts
    # carrying amends_request_id are covered, so no other request is touched.
    await db[DOCUMENT_REQUESTS_COLLECTION].create_index(
        [("barn_id", 1), ("id", 1)], unique=True, name="agreement_amendment_drafts_once",
        partialFilterExpression={"amends_request_id": {"$exists": True}})
    _indexed.add(db.name)


async def record_for(db, request: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    return await db[COLLECTION].find_one({"barn_id": request["barn_id"], "subject_id": request["id"]}, {"_id": 0})


def _signed_by(request: Dict[str, Any]) -> Dict[str, Any]:
    """Who signed the agreement and when, and the day it took effect, as version 1 records them. A minor's was agreed
    by the guardian whose signature counted, on the day their copy completed (guardian_consent.completed_at; the lead's
    point 2): settle never writes a time on the request. A minor's also records which copy that was (counted_copy)."""
    consent = _consent(request) if by_guardians(request) else {}
    if consent:
        when = str(consent.get("completed_at") or _now())
    else:
        when = str(request.get("provider_event_at") or request.get("updated_at") or request.get("created_at") or _now())
    day = _utc_day(when) or _now()[:10]   # the UTC day, as the cover and settle read it (CodeRabbit on #2095)
    return {"decided_by": str(consent.get("guardian_user_id") or "") if consent else request["subject_user_id"],
            "decided_at": when, "effective_from": day, **({"counted_copy": consent["row_id"]} if consent else {})}


def _baseline(request: Dict[str, Any], signed: Dict[str, Any], acceptors: List[str]) -> Dict[str, Any]:
    """The signed agreement as version 1 (see _signed_by)."""
    by = _signed_by(request)
    record = al.agreed_baseline(
        SUBJECT, subject_id=request["id"], offeror_id=barn_side(request["barn_id"]),
        acceptor_ids=acceptors, effective_from=by["effective_from"], agreed_by=by["decided_by"],
        agreed_at=by["decided_at"],
        terms={"before_text_version_id": signed["version_id"], "before_text_sha256": signed["sha256"],
               "text_version_id": signed["version_id"], "text_version": signed["version"],
               "text_sha256": signed["sha256"], "effects": "As signed."})
    if by.get("counted_copy"):
        record["versions"][0]["counted_copy"] = by["counted_copy"]
    return {**record, "barn_id": request["barn_id"], "template_id": request.get("template_id")}


async def _text(db, barn_id: str, version_id: str) -> Optional[Dict[str, Any]]:
    try:
        return await texts.get(db, barn_id=barn_id, version_id=version_id)
    except texts.AgreementTextError as error:
        raise HTTPException(409, error.message)


async def _settle_approvals(db, request: Dict[str, Any], record: Dict[str, Any]) -> Dict[str, Any]:
    """An approval whose draft waits, to be signed or for its signed copy to be verified, is in the way of a new proposal
    (one in effect is refused after this, by _require_newest; one that ended unsigned lapses, see _settle)."""
    record, waiting = await _settle(db, request, record)
    if waiting:
        from core import signed_copy_readers as readers
        held = [await _held(db, request, version) for version in record.get("versions") or []]
        if readers.NOT_CHECKED in held:
            raise HTTPException(409, CHANGE_NOT_CHECKED)
        if readers.CHECKING in held:
            raise HTTPException(409, CHANGE_BEING_CHECKED)
        raise HTTPException(409, "An approved amendment of this agreement is waiting to be signed. Propose again "
                                 "once it is signed, or after it lapses unsigned.")
    return record


async def _held(db, request: Dict[str, Any], version: Dict[str, Any]) -> Optional[str]:
    """For an approved change that is signed but not in effect: where the signed copy it rests on stands (_copy_stands).
    None for any other: not signed yet, in effect, or ended."""
    if version.get("number", 1) <= 1 or version.get("status") != al.ACCEPTED or version.get("effective_from_actual"):
        return None
    draft = await db[DOCUMENT_REQUESTS_COLLECTION].find_one(
        {"id": version.get("new_request_id"), "barn_id": request["barn_id"], "local_status": SIGNED}, {"_id": 0})
    return await _copy_stands(db, draft) if draft else None


async def _settle(db, request: Dict[str, Any], record: Dict[str, Any]):
    """What each approval's draft has come to, recorded on its version:

    * ended unsigned (voided, declined, expired): the version lapses (LAPSED), so it never governs, never stands in a
      later comparison and never needs superseding; the signed agreement stands;
    * signed: the version keeps its proposed ``effective_from`` and gains ``effective_from_actual``, the later of that
      date and the day it was signed (UTC), so an amendment never takes effect before its signature (lead, #1701
      comment 7708779271). A signature with no recorded time counts from the day it is seen, never earlier;
    * signed, but with signed copies being checked and the copy it rests on not verified (still being checked, failed or
      not matching): it waits as an unsigned one does, and a later read that finds the copy verified settles it, by the
      rule a lease starts by (FF-30-R006, docusign_signed_copies.rests_on_verified_copy). One already in effect stays.

    A minor's signed agreement (version 1) follows the copy that counts: settle moves the consent to an earlier
    completion heard later (guardian_envelopes.settle), so the guardian and day it was first recorded with may not be the
    ones that count (CodeRabbit 4971749756 on #2095). Only who signed, when and its day are written again, with the
    hash that covers that day: every copy carried the same text, and no other version is touched.

    Returns the record, and whether any approval still waits, to be signed or for its signed copy to be verified."""
    from core import docusign_signed_copies as copies
    changes, waiting = {}, False
    signed_copy = _consent(request).get("row_id") if by_guardians(request) else None
    first = next((v for v in record.get("versions") or [] if v.get("number") == 1), None)
    if signed_copy and first and first.get("counted_copy") != signed_copy:
        # The caller read the request before the record, so a newer read may have written version 1 from a consent
        # newer than this one: the request is read again, after the record, and version 1 follows the consent it holds
        # now, never an older one (CodeRabbit's architecture finding 3 on #2117). A record saved since this one was
        # read is refused by its revision.
        current = await db[DOCUMENT_REQUESTS_COLLECTION].find_one(
            {"id": request["id"], "barn_id": request["barn_id"]}, {"_id": 0}) or request
        signed_copy = _consent(current).get("row_id") if by_guardians(current) else None
        if signed_copy and first.get("counted_copy") != signed_copy:
            by = _signed_by(current)
            if not _utc_day(_consent(current).get("completed_at")):
                # No completion time for the copy that counts: version 1 keeps its own day and time, never the time
                # it is read (the lead on #2117, 7882430142, change 5).
                by = {**by, "decided_at": first.get("decided_at"), "effective_from": first.get("effective_from")}
            # Its hash covers its day, so it is made again for the day it has now (CodeRabbit 4986753177 on #2117).
            changes[1] = {**by, "terms_hash": al.terms_hash({**first, **by})}
    for version in record.get("versions") or []:
        if version.get("status") != al.ACCEPTED or version.get("number", 1) <= 1:
            continue
        draft = await db[DOCUMENT_REQUESTS_COLLECTION].find_one(
            {"id": version.get("new_request_id"), "barn_id": request["barn_id"]},
            {"_id": 0, "id": 1, "barn_id": 1, "local_status": 1, "provider_status_changed_at": 1, "provider_event_at": 1,
             "signer_roles": 1, "minor_status": 1, "guardian_fanout": 1, "guardian_consent": 1, copies.FIELD: 1}) or {}
        status = draft.get("local_status")
        guardians = by_guardians(draft) if draft else False
        if status in LAPSED:
            changes[version["number"]] = {"status": LAPSED_VERSION, "lapsed_because": status, "lapsed_at": _now()}
        elif status == SIGNED and guardians and not _consent(draft):
            # A minor's reads completed before a guardian's signature counts (signed copies being checked): it doesn't
            # govern until it does (the lead's point 3).
            waiting = True
        elif status == SIGNED:
            counted = _consent(draft).get("row_id") if guardians else None
            # A minor's is worked out again when another copy counts: settle moves the consent to an earlier
            # completion heard later (guardian_envelopes.settle), so the day read first may not be the one that counts
            # (CodeRabbit on #2095). Read again from the same copy, it changes nothing.
            if not version.get("effective_from_actual") or (guardians and version.get("counted_copy") != counted):
                if not await copies.rests_on_verified_copy(db, draft):
                    # Not in effect yet, it waits. In effect already, it stays as it is, dated by the copy that counted.
                    waiting = waiting or not version.get("effective_from_actual")
                    continue
                # The completion's own time first: a completion with no status time leaves the earlier view's time
                # in provider_status_changed_at (as guardian_envelopes._completion_key reads them). A minor's: when the
                # counted copy completed, since settle writes no time on the request (the lead's point 2).
                signed_at = _consent(draft).get("completed_at") if guardians else \
                    draft.get("provider_event_at") or draft.get("provider_status_changed_at")
                day = _utc_day(signed_at) if signed_at else None
                if not day:
                    signed_at, day = _now(), _now()[:10]
                changes[version["number"]] = {"signed_at": str(signed_at),
                                              "effective_from_actual": max(version["effective_from"], day),
                                              **({"counted_copy": counted} if guardians else {})}
        else:
            waiting = True
    if changes:
        after = {**record, "versions": [{**v, **changes[v["number"]]} if v.get("number") in changes else v
                                        for v in record["versions"]]}
        record = await al.save(db, COLLECTION, record, after)
    return record, waiting


VOID_CLAIM = "amendment_void_claim"   # one void of a sent draft at a time: one DocuSign call, one audit
VOID_CLAIM_SECONDS = 120               # a claim left by a void that never finished is taken over after this
# A void of this envelope began, and DocuSign may have done it: kept apart from the claim and from provider_attention,
# which a webhook may clear, so a retry still asks DocuSign (the lead on #2068, 7787249496). No webhook writes it.
VOID_INTENT = "amendment_void_intent"
VOID_OUTCOME = "amendment_void_outcome"   # how DocuSign had it, written with the void itself (CodeRabbit on #2068)
VOIDED_HERE = "amendment_draft_voided"   # voided_reason: an amendment draft voided here, which no event moves
FINAL_HERE = ("voided", "completed", "declined", "expired")
VOID_UNREACHABLE = "DocuSign couldn't be reached, so this draft wasn't voided. Try again."
VOID_SIGN_IN_FAILED = "This app couldn't sign in to DocuSign, so this draft wasn't voided. Try again."


async def void_draft(db, *, request: Dict[str, Any], user: Dict[str, Any], number: int) -> Tuple[Dict[str, Any], str]:
    """Barn management voids an approved amendment's draft while it is unsent, so a draft that can't be sent (its
    template's text moved on) never holds the agreement for good: the approval lapses and the signed agreement stands,
    open to another proposal. A draft already sent ends through its envelope (voided, declined or expired there), and
    lapses then, unless DocuSign reported a status this app doesn't know: that envelope is voided there first.

    With signed copies being checked (FF-30-R006), a signed change whose copy can't be verified would wait for good, so
    it is staff's to end here too (_void_unverified); one still being checked isn't, and one in effect never is.

    However it ends, never one that a further change rests on (_require_none_rests_on).

    Returns the record and how DocuSign had it, for the audit: "not_sent", "voided", "already_voided", "missing" or
    "signed_not_verified"."""
    record = await record_for(db, request)
    if not record:
        raise HTTPException(404, "No amendment of this agreement was found.")
    version = next((v for v in record.get("versions") or [] if v.get("number") == number), None)
    if not version or number <= 1 or version.get("status") != al.ACCEPTED or not version.get("new_request_id"):
        raise HTTPException(409, "Only an approved amendment's draft can be voided.")
    await ensure_drafts(db, request, record)
    draft_id = version["new_request_id"]
    scope = {"id": draft_id, "barn_id": request["barn_id"], "amends_request_id": request["id"]}
    draft = await db[DOCUMENT_REQUESTS_COLLECTION].find_one(
        scope, {"_id": 0, "local_status": 1, "provider_envelope_id": 1, "provider_attention": 1, VOID_INTENT: 1,
                "docusign_send.sent.account_id": 1, "signer_roles": 1, "minor_status": 1, "guardian_fanout": 1,
                "guardian_consent": 1, "guardian_attention": 1}) or {}
    now = _now()
    voiding = {"$set": {"status": "voided", "local_status": "voided", "voided_at": now, "updated_at": now,
                        "voided_by_user_id": user.get("id"), "voided_reason": VOIDED_HERE,
                        # so the documents list never shows "Needs attention" beside "voided"
                        "provider_attention": False},
               "$unset": {VOID_CLAIM: "", VOID_INTENT: ""}}
    held, minors = await _held(db, request, version), bool(draft) and by_guardians(draft)
    if held:
        from core import signed_copy_readers as readers
        if held != readers.NOT_CHECKED:
            raise HTTPException(409, DRAFT_BEING_CHECKED)
        # The copy that counted before it was judged above: never one that came to count since.
        counted = _consent(draft).get("row_id") if minors else None
        if minors:
            await _require_copies_ended(db, scope, counted)
        if not minors or _consent(draft):
            return await _void_unverified(db, request, record, scope, voiding, counted), "signed_not_verified"
    if minors:   # none counted: once its copies have all ended, it ends as before ("copies_ended")
        return await _void_guardian_draft(db, request, record, scope, voiding, user)
    envelope = draft.get("provider_envelope_id")
    # An unknown DocuSign status marks the row: under the webhook gate only by the flag, its status kept (sent, say).
    # A void of this envelope that began and may have reached DocuSign is asked again, whatever a webhook did since.
    intended = envelope and (draft.get(VOID_INTENT) or {}).get("envelope") == envelope
    if envelope and (draft.get("local_status") == ATTENTION or draft.get("provider_attention") is True or intended):
        _require_same_account(draft)
        # A signed change reads this too once DocuSign reports such a status with the webhook gate off.
        await _require_none_rests_on(db, scope)
        return await _void_sent_draft(db, request, record, scope, envelope, voiding, user, now)
    # Not while a send of it may have reached DocuSign: a send that may post records its attempt as uncertain in the
    # same write that claims the draft (core/docusign_envelopes.send), and that claim refuses a voided draft, so
    # whichever comes first, the other is refused.
    voided = await db[DOCUMENT_REQUESTS_COLLECTION].update_one(
        {**scope, "local_status": "draft", "provider_envelope_id": None,
         "docusign_send.uncertain.0": {"$exists": False}},
        {**voiding, "$set": {**voiding["$set"], VOID_OUTCOME: "not_sent"}})
    if voided.matched_count != 1:
        raise HTTPException(409, "This amendment's draft has been sent for signature, or a send of it may have "
                                 "reached DocuSign, so it isn't voided here. It ends through its envelope.")
    return await _settle_after_void(db, request, record), "not_sent"


async def _require_copies_ended(db, scope: Dict[str, Any], counted: Optional[str]) -> None:
    """A minor's signed change is staff's to end only once every guardian's copy has ended: none is still open at
    DocuSign, and no signature could yet come to count. One could while a signed copy is still being checked, waits for
    the reports of who is withheld to be read, or waits for its follow-up (docusign_signed_copies: it settles which
    copy counts). A copy that failed waits for its follow-up too: only the first in order can count, so a verified one
    behind it doesn't until then. ``counted``, the copy judged, doesn't: only an earlier signature replaces it. With
    none counted, _void_guardian_draft waits until they are settled. One already settled that doesn't count holds
    nothing, or staff could never end the change."""
    from core import docusign_signed_copies as copies
    from core import guardian_envelopes as fanout
    rows = await db[DOCUMENT_REQUESTS_COLLECTION].find(
        {fanout.PARENT_FIELD: scope["id"], "barn_id": scope["barn_id"]}, {"_id": 0}).to_list(None)
    if fanout.copies_out(rows):
        raise HTTPException(409, COPY_OUT)
    for row in rows:
        if row.get("local_status") != SIGNED:
            continue
        copy = row.get(copies.FIELD) or {}
        if copy.get("state") not in copies.FINAL \
                or (counted and row["id"] != counted and not copy.get(copies.FOLLOWED_UP)) \
                or (row.get(fanout.WITHHELD_CHECK) or {}).get("state") == "unread":
            raise HTTPException(409, SIGNATURE_BEING_CHECKED)


async def _further_change(db, request: Dict[str, Any]) -> Optional[str]:
    """What staff are told while a change to this one is still open, or None: one waiting for a decision, which staff
    withdraw, or one approved whose draft hasn't ended. Read from the approvals, which are saved before their drafts
    (decide), so one whose draft isn't written yet counts too."""
    versions = (await record_for(db, request) or {}).get("versions") or []
    if any(v.get("status") == al.PROPOSED for v in versions):
        return FURTHER_CHANGE_PROPOSED
    drafts = [v["new_request_id"] for v in versions if v.get("status") == al.ACCEPTED and v.get("new_request_id")]
    ended = await db[DOCUMENT_REQUESTS_COLLECTION].count_documents(
        {"barn_id": request["barn_id"], "id": {"$in": drafts}, "local_status": {"$in": sorted(LAPSED)}})
    return FURTHER_CHANGE_OPEN if ended < len(drafts) else None


async def _require_none_rests_on(db, scope: Dict[str, Any]) -> None:
    """Refuses a void that would leave a further change, signed or still open, resting on a voided one, whether or not
    signed copies are being checked. Only a signed change has one (_require_amendable; a minor's, once a signature
    counts), so the voids of a draft that was never signed don't ask."""
    await _require_newest(db, scope, "change")
    further = await _further_change(db, scope)
    if further:
        raise HTTPException(409, further)


async def _void_unverified(db, request: Dict[str, Any], record: Dict[str, Any], scope: Dict[str, Any],
                           voiding: Dict[str, Any], counted: Optional[str]) -> Dict[str, Any]:
    """Ends a signed change whose signed copy failed its check or doesn't match, an adult's or a minor's: its approval
    lapses and the signed agreement stands. Nothing is voided at DocuSign, where it is signed. Never one that has been
    amended since, or that has a further change still open, proposed or approved: that one rests on it.

    The write checks again that it still rests on that copy: its own, or for a minor's ``counted``, the guardian's copy
    void_draft judged. Both states are final (docusign_signed_copies.FINAL), so a copy read as ended stays ended."""
    from core import docusign_signed_copies as copies
    from core import guardian_envelopes as fanout
    requests = db[DOCUMENT_REQUESTS_COLLECTION]
    await _require_none_rests_on(db, scope)
    same = {f"{fanout.CONSENT_FIELD}.row_id": counted} if counted else \
        {f"{copies.FIELD}.state": {"$in": [copies.FAILED, copies.MISMATCH]}}
    voided = await requests.update_one(
        {**scope, "local_status": SIGNED, **same},
        {**voiding, "$set": {**voiding["$set"], VOID_OUTCOME: "signed_not_verified"}})
    if voided.matched_count != 1:
        raise HTTPException(409, "This draft changed while it was being ended. Reload it.")
    return await _settle_after_void(db, request, record)


# Ends as the account screens do (the lead on #2077, 7792701322): staff can't settle it here, so they know where to turn.
OTHER_ACCOUNT = ("This draft's envelope was sent from another DocuSign account than the one this app uses now, so "
                 "it can't be checked or voided here, and that account's updates don't reach this app while it uses "
                 "another. Please contact support.")
NOT_VOIDABLE = ("DocuSign says this envelope can no longer be voided: it may already be signed or declined there. Its "
                "status will arrive from DocuSign.")


def _require_same_account(draft: Dict[str, Any]) -> None:
    """A 404 from the account in use says nothing of an envelope sent from another one, so a void never lapses it as
    missing (CodeRabbit on #2068): refused before DocuSign is asked, with nothing written. A send with no account on
    record (made before sends recorded one) is voided as before."""
    sent_from = (((draft.get("docusign_send") or {}).get("sent") or {}).get("account_id") or "").strip()
    in_use = (os.environ.get("DOCUSIGN_ACCOUNT_ID") or "").strip()
    if sent_from and sent_from != in_use:
        raise HTTPException(409, OTHER_ACCOUNT)


COPY_OUT = ("A guardian's copy of this draft has been sent for signature, or a send of it may have reached DocuSign, "
            "so it isn't voided here. It ends through its copies.")


GUARDIAN_DRAFT_BUSY = ("This draft is being sent or voided just now, so it isn't voided here. Try again in a few "
                      "minutes.")
DRAFT_ENDED = "This draft has ended already. Reload it to see where it stands."
SIGNATURE_BEING_CHECKED = ("A guardian has signed this draft, and the signature is still being checked, so it isn't "
                           "voided here. Try again shortly.")


async def _void_guardian_draft(db, request: Dict[str, Any], record: Dict[str, Any], scope: Dict[str, Any],
                               voiding: Dict[str, Any], user: Dict[str, Any]) -> Tuple[Dict[str, Any], str]:
    """A minor's draft goes out as one copy per guardian, and stays a draft until fan_out finishes sending them, so
    its own row says nothing of a copy already out (the lead's point 4). Refused while any copy has an envelope or a
    send that may have reached DocuSign; otherwise it is voided as any unsent draft ("not_sent").

    Every copy ended with none counted (``guardian_attention``) leaves nothing to void at DocuSign and nothing that
    ever lapses on its own, so it ends here: voided, and its approval lapses ("copies_ended").

    The void holds the draft's claim (VOID_CLAIM) before it reads the copies, and a send of its copies holds the draft
    too (guardian_envelopes.SEND_CLAIM, taken by routes/docusign_sending before any copy goes): neither is taken
    while the other is held, so a void never reads "no copy out" just before a copy goes, and a send never starts on
    a draft being voided or voided already (CodeRabbit on #2095). A draft already final here is never claimed, so it
    is ended once, by one void, with one actor and one audit entry."""
    from core import docusign_envelopes as envelopes
    from core import guardian_envelopes as fanout
    requests = db[DOCUMENT_REQUESTS_COLLECTION]
    clock = datetime.now(timezone.utc)
    claim_id = uuid.uuid4().hex
    # A draft that reads "completed" because a guardian signed, but whose copies all ended with none counted (a signed
    # copy that failed its check: guardian_attention, no consent), has ended at DocuSign only. It is still staff's to
    # end, as the copies_ended branch below does; refused here, the change could never be proposed again
    # (CodeRabbit 4971749768 on #2095).
    uncounted = {"local_status": "completed", "guardian_attention": {"$exists": True},
                 fanout.CONSENT_FIELD: {"$exists": False}}
    took = await requests.update_one(
        {**scope,
         "$and": [{"$or": [{"local_status": {"$nin": list(FINAL_HERE)}}, uncounted]},
                  {"$or": [{VOID_CLAIM: {"$exists": False}},
                           {f"{VOID_CLAIM}.at": {"$lt": (clock - timedelta(seconds=VOID_CLAIM_SECONDS)).isoformat()}}]},
                  {"$or": [{fanout.SEND_CLAIM: {"$exists": False}},
                           {f"{fanout.SEND_CLAIM}.at": {"$lt": (clock - envelopes.CLAIM_STALE_AFTER).isoformat()}}]}]},
        {"$set": {VOID_CLAIM: {"id": claim_id, "at": clock.isoformat(), "by_user_id": user.get("id")}}})
    if took.matched_count != 1:
        ended = await requests.find_one({**scope, "local_status": {"$in": list(FINAL_HERE)}, "$nor": [uncounted]},
                                        {"_id": 1})
        raise HTTPException(409, DRAFT_ENDED if ended else GUARDIAN_DRAFT_BUSY)
    mine = {**scope, f"{VOID_CLAIM}.id": claim_id}
    committed = False
    try:
        draft = await requests.find_one(mine, {"_id": 0, "guardian_attention": 1, fanout.CONSENT_FIELD: 1}) or {}
        copies = await requests.find(
            {fanout.PARENT_FIELD: scope["id"], "barn_id": scope["barn_id"]},
            {"_id": 0, "local_status": 1, "provider_envelope_id": 1, "docusign_send.uncertain": 1}).to_list(None)
        # A copy signed with no consent recorded and nothing for staff is a signature still being settled: one the
        # reports couldn't be read for yet (it waits, "unread"), or one between DocuSign's "completed" and the
        # consent's write. Voided now, the consent's write would skip the voided draft, and a signature that would
        # have counted is lost, so the void waits for it (the lead on #2117 at ecd49964, point 1).
        if not draft.get(fanout.CONSENT_FIELD) and not draft.get("guardian_attention") and any(
                c.get("local_status") == "completed" for c in copies):
            raise HTTPException(409, SIGNATURE_BEING_CHECKED)
        # Also a draft none of whose copies is out, of which one went (a withheld guardian's, voided as such, beside a
        # copy that never went or none): nothing can complete it, so staff end it here (the independent review of
        # round 7 on #2117, finding 1).
        if not draft.get(fanout.CONSENT_FIELD) and copies and not fanout.copies_out(copies) and (
                draft.get("guardian_attention") or any(c.get("provider_envelope_id") for c in copies)):
            ended = await requests.update_one({**mine, fanout.CONSENT_FIELD: {"$exists": False}}, voiding)
            if ended.matched_count != 1:
                raise HTTPException(409, "This draft changed while it was being ended. Reload it.")
            committed = True
            return await _settle_after_void(db, request, record), "copies_ended"
        if any(c.get("provider_envelope_id") or (c.get("docusign_send") or {}).get("uncertain") for c in copies):
            raise HTTPException(409, COPY_OUT)
        voided = await requests.update_one(
            {**mine, "local_status": "draft", "provider_envelope_id": None,
             "docusign_send.uncertain.0": {"$exists": False}},
            {**voiding, "$set": {**voiding["$set"], VOID_OUTCOME: "not_sent"}})
        if voided.matched_count != 1:
            raise HTTPException(409, "This amendment's draft has been sent for signature, or a send of it may have "
                                     "reached DocuSign, so it isn't voided here. It ends through its copies.")
        committed = True
        return await _settle_after_void(db, request, record), "not_sent"
    finally:
        # Ended, the void's write let the claim go with it, so nothing is written again (CodeRabbit 4971749775 on
        # #2095: a failure of that write replaced a committed void's answer, and its audit entry was never written).
        # Refused or failed, it is let go here, and a failure to is logged, never the answer: the claim is taken over
        # after VOID_CLAIM_SECONDS.
        if not committed:
            try:
                await requests.update_one(mine, {"$unset": {VOID_CLAIM: ""}})
            except PyMongoError as error:
                logger.warning("agreement amendment of %s: the void's claim on its draft wasn't let go (%s); it is "
                               "taken over once stale", request["id"], type(error).__name__)


async def _void_sent_draft(db, request: Dict[str, Any], record: Dict[str, Any], scope: Dict[str, Any], envelope: str,
                           voiding: Dict[str, Any], user: Dict[str, Any], now: str) -> Tuple[Dict[str, Any], str]:
    """Its envelope exists and DocuSign may still report on it, so it is voided there first; voided only here, the
    approval could lapse while the envelope is signed.

    One void at a time holds the draft's claim, which carries its own id (CodeRabbit on #2068): only the void holding
    it commits, answers success and lets it go, so a void that stalls past VOID_CLAIM_SECONDS and loses it to another
    does neither. A draft already final here is never claimed. Taking the claim records the void's intent
    (VOID_INTENT), kept until the void commits here or DocuSign clearly didn't void, so a retry after an unknown
    outcome or a failed local write still asks DocuSign. When an earlier void left an intent, only DocuSign saying the
    envelope is signed or declined clears it: a refused sign-in says nothing of that earlier void (CodeRabbit on
    #2077). That earlier intent is read from the row the claim takes, so a void that started and ended after this one
    read the draft still counts (the lead on #2077, 7792701322). The claim checks again that the draft qualifies, so a
    void that read an intent another void has since cleared never asks DocuSign."""
    requests = db[DOCUMENT_REQUESTS_COLLECTION]
    stale = (datetime.now(timezone.utc) - timedelta(seconds=VOID_CLAIM_SECONDS)).isoformat()
    claim_id = uuid.uuid4().hex
    before = await requests.find_one_and_update(
        {**scope, "provider_envelope_id": envelope, "local_status": {"$nin": list(FINAL_HERE)},
         "$and": [{"$or": [{"local_status": ATTENTION}, {"provider_attention": True},
                           {f"{VOID_INTENT}.envelope": envelope}]},
                  {"$or": [{VOID_CLAIM: {"$exists": False}}, {f"{VOID_CLAIM}.at": {"$lt": stale}}]}]},
        {"$set": {VOID_CLAIM: {"id": claim_id, "at": now, "by_user_id": user.get("id")},
                  VOID_INTENT: {"envelope": envelope, "at": now, "by_user_id": user.get("id")}}},
        projection={"_id": 0, VOID_INTENT: 1}, return_document=ReturnDocument.BEFORE)
    if before is None:
        held = await requests.find_one({**scope, f"{VOID_CLAIM}.at": {"$gte": stale}}, {"_id": 0, "id": 1})
        if held:
            raise HTTPException(409, "This draft is already being voided. Reload it in a moment.")
        raise HTTPException(409, "This draft's status changed while it was being voided. Reload it.")
    earlier_intent = (before.get(VOID_INTENT) or {}).get("envelope") == envelope
    mine = {**scope, f"{VOID_CLAIM}.id": claim_id}
    try:
        how = await _void_at_docusign(envelope)
        committing = {**voiding, "$set": {**voiding["$set"], VOID_OUTCOME: how}}
        # Voided (or gone) at DocuSign is voided here, whatever a late webhook left meanwhile, a "sent" say (the
        # lead's #1999 item 1), unless the row is already final here.
        voided = await requests.update_one(
            {**mine, "provider_envelope_id": envelope, "local_status": {"$nin": list(FINAL_HERE)}}, committing)
        if voided.matched_count != 1:
            now_draft = await requests.find_one(
                scope, {"_id": 0, "local_status": 1, "provider_envelope_id": 1, VOID_CLAIM: 1}) or {}
            if (now_draft.get(VOID_CLAIM) or {}).get("id") != claim_id:
                # Taken over by another void, which now owns the commit and its audit.
                raise HTTPException(409, "This draft is already being voided. Reload it in a moment.")
            # DocuSign's voided webhook may have landed meanwhile: the same envelope voided here too is this void.
            if now_draft.get("local_status") != "voided" or now_draft.get("provider_envelope_id") != envelope:
                raise HTTPException(409, "This draft's status changed while it was being voided. Reload it.")
            # Taken as this void, it is marked voided here as the direct commit is, so no later event moves it; the
            # write matches only the draft still voided on this envelope (CodeRabbit on #2077).
            taken = await requests.update_one(
                {**mine, "provider_envelope_id": envelope, "local_status": "voided"},
                {"$unset": {VOID_CLAIM: "", VOID_INTENT: ""},
                 "$set": {VOID_OUTCOME: how, "voided_reason": VOIDED_HERE, "voided_by_user_id": user.get("id"),
                          "provider_attention": False}})
            if taken.matched_count != 1:
                raise HTTPException(409, "This draft's status changed while it was being voided. Reload it.")
    except HTTPException as refused:
        # DocuSign clearly didn't void (the sign-in was refused, or it is signed or declined there): no intent is
        # left. Anything else keeps it, so the next void asks DocuSign again.
        clear = ((refused.status_code == 409 and refused.detail == NOT_VOIDABLE)
                 or (refused.status_code == 502 and refused.detail == VOID_SIGN_IN_FAILED and not earlier_intent))
        await requests.update_one(mine, {"$unset": {VOID_CLAIM: "", **({VOID_INTENT: ""} if clear else {})}})
        raise
    except BaseException:
        await requests.update_one(mine, {"$unset": {VOID_CLAIM: ""}})
        raise
    return await _settle_after_void(db, request, record), how


async def _void_at_docusign(envelope_id: str) -> str:
    """How DocuSign has the envelope once it is voided there: "voided" (now), "already_voided" (an earlier void whose
    local write failed, say) or "missing" (DocuSign has no such envelope: a 404 from the void and from the status
    read, the lead's #1999 item 3). Signed or declined there is refused (409); 502 when DocuSign can't be asked."""
    from core import docusign_envelopes as envelopes
    try:
        outcome = await asyncio.to_thread(envelopes.void_envelope, os.environ, envelope_id,
                                          reason="The barn withdrew this amendment before it was signed.")
        if outcome == "voided":
            return "voided"
        status = await asyncio.to_thread(envelopes.envelope_status, os.environ, envelope_id)
    except envelopes.DocuSignSignInFailed:   # a RuntimeError too: the sign-in was refused, DocuSign was reached
        raise HTTPException(502, VOID_SIGN_IN_FAILED)
    except RuntimeError:
        raise HTTPException(502, VOID_UNREACHABLE)
    if status == "voided":
        return "already_voided"
    if status == envelopes.ENVELOPE_MISSING:
        return "missing"
    raise HTTPException(409, NOT_VOIDABLE)


async def _settle_after_void(db, request: Dict[str, Any], retained: Dict[str, Any]) -> Dict[str, Any]:
    """The void is committed, so it is answered as done (and audited) whatever the settle meets: a settle that loses a
    revision race, or a database error, tries once more on a fresh read, then leaves the lapse to the next read. If
    even the last read fails, the record read before the void answers (CodeRabbit and the lead on #1999)."""
    for _ in range(2):
        try:
            current = await record_for(db, request)
            retained = current or retained
            record, _ = await _settle(db, request, current)
            return record
        except HTTPException as error:
            if error.status_code != 409:
                raise
        except PyMongoError:
            logger.warning("agreement amendment of %s: settle after a void failed; the next read settles it",
                           request["id"])
    try:
        return await record_for(db, request) or retained
    except PyMongoError:
        logger.warning("agreement amendment of %s: the read after a void failed; answered from the earlier read",
                       request["id"])
        return retained


NOTICE_EVENT = "document_request.amendment_proposed"


def _notice_id(request: Dict[str, Any], number: int, user_id: Optional[str] = None) -> str:
    """One notice per request, change and person told: a retry or a second save never tells them twice."""
    key = f"{request['id']}|amendment_proposed|{number}|{user_id or request.get('subject_user_id') or ''}"
    return "ntf_" + hashlib.sha256(key.encode()).hexdigest()[:32]


async def _told_whom(db, request: Dict[str, Any]) -> List[str]:
    """Who hears of a proposed change: the signer, or each guardian deciding a minor's agreement, directly, as
    guardian_envelopes._notify writes them; never the minor (the lead's option A)."""
    if by_guardians(request):
        return (await deciders(db, request))["deciders"]
    return [str(request["subject_user_id"])]


async def tell_signer(db, *, request: Dict[str, Any], number: int) -> bool:
    """Whoever decides hears of a proposed change in the app (the bell only; never email, SMS or push), naming the
    agreement and the barn (lead's condition on #2000). The link opens that document on My Documents; the bell switches
    to the row's barn first (NotificationsBell). False when any notice couldn't be written or reached nobody
    (in_app_notices.outcome): the proposal stands either way, and the staff read says so."""
    from core import in_app_notices
    now = _now()
    told = True
    try:
        # Read again: a withdrawal (or decision) landing after the save is not told (the lead's review of #2002). One
        # landing after this read still opens a card that says nothing is waiting (OwnerDocuments).
        record = await record_for(db, request) or {}
        version = next((v for v in record.get("versions") or [] if v.get("number") == number), None)
        if not version or version.get("status") != al.PROPOSED:
            logger.info("agreement amendment: change %s of request %s is no longer proposed; its notice isn't written",
                        number, request.get("id"))
            return False
        whom = await _told_whom(db, request)
        from core.tenancy import find_barn_doc   # the barn's one record, also before its profile is migrated
        barn = await find_barn_doc(db, request["barn_id"], {"_id": 0, "name": 1}) or {}
        agreement = str(request.get("display_name") or "Your agreement")
        where = str(barn.get("name") or "").strip()
        title = f"{agreement} at {where}: a change is proposed" if where else f"{agreement}: a change is proposed"
        summary = ("Read what changes in My Documents, then approve or decline it there. Any of the child's guardians "
                   "may decide, and the first decision counts. Nothing changes until a guardian signs the updated "
                   "agreement.") if by_guardians(request) else \
            ("Read what changes in My Documents, then approve or decline it there. Nothing changes until you sign the "
             "updated agreement.")
        # Never to a guardian withheld from notices about this student, a routed copy included: a decider who is a
        # minor has notices routed to their own guardians, read for that minor's profile only. The same rule as
        # guardian_envelopes._notify, failing closed: when who is withheld can't be read, nobody is told (the lead on
        # #2117, 7882430142, change 4).
        from core import safeguarding
        try:
            withheld = {str(g) for g in await safeguarding.guardian_notice_exceptions(
                db, request.get("subject_student_profile_id")) if g}
        except PyMongoError as error:
            logger.warning("agreement amendment: who is withheld from notices about request %s wasn't read (%s), so "
                           "nobody is told of change %s", request.get("id"), type(error).__name__, number)
            return False
        with in_app_notices.excluding_guardians(withheld):
            for user_id in whom:
                if str(user_id) in withheld:
                    continue
                notice_id = _notice_id(request, number, user_id)
                written = await in_app_notices.update_one(db, {"id": notice_id}, {"$setOnInsert": {
                    "id": notice_id, "user_id": user_id, "event_id": request["id"],
                    "event_type": NOTICE_EVENT, "category": "account", "title": title[:200], "summary": summary,
                    "link": f"/owner-documents?document={quote(str(request['id']), safe='')}",
                    "barn_id": request["barn_id"],
                    "task_id": None, "subject_horse_ids": [], "occurred_at": now, "read_at": None, "created_at": now}},
                    upsert=True)
                told = told and in_app_notices.outcome(written) is None
    except Exception as failure:  # noqa: BLE001 - the proposal stands; the staff read says the signer wasn't told
        logger.warning("agreement amendment: the notice for request %s change %s wasn't written (%s)",
                       request.get("id"), number, type(failure).__name__)
        return False
    return told and bool(whom)


async def signer_told(db, *, request: Dict[str, Any], number: int) -> bool:
    """Whether everyone who decides has this change's notice on record (written by tell_signer under its fixed ids): for
    a minor's agreement, each guardian deciding now, so one verified since and never told reads as not told."""
    try:
        whom = await _told_whom(db, request) if by_guardians(request) else [None]
    except HTTPException:   # nobody decides now (the student reads as an adult, say): nobody is told either
        return False
    if not whom:
        return False
    found = await db.notifications.count_documents({"id": {"$in": [_notice_id(request, number, u) for u in whom]}})
    return found == len(whom)


async def _check_printable(db, request: Dict[str, Any], *, number: int, text_row: Dict[str, Any],
                           effective_from: Any, effects: Any, signed: Dict[str, Any], signer: bool = False) -> None:
    """Render the whole document the draft would send, its cover page included, and refuse what wouldn't print, before
    a proposal or an approval is saved (the lead's reviews of #2009 and #2012): the signing marker anywhere but the
    signature blocks, a character no font can draw, a line cut off at the margin, or more than the page limit. The
    barn's countersigner is chosen at send, so a stand-in name holds its place; send checks the printed page again
    with the real names. The signer, approving, is told what they can do, not what staff would (point 4)."""
    from core import docusign_envelopes as envelopes
    block = {"number": number, "original_request_id": (request.get("amendment") or {}).get("original_request_id")
             or request["id"], "effective_from": effective_from,
             "amends": {"request_id": request["id"], "display_name": request.get("display_name"),
                        "text_version": signed.get("version"), "signed_on": await signing_day(db, request)},
             "effects": effects}
    if by_guardians(request):
        # Each guardian's copy: the barn countersigns first where it must, and the guardian last (child_row).
        countersigned = "facility_countersigner" in (request.get("signer_roles") or [])
        roles = (["facility_countersigner"] if countersigned else []) + ["guardian"]
        names = {"guardian": "Guardian"}
    else:
        roles = request.get("signer_roles") or ["subject"]
        subject = await db.users.find_one({"id": request.get("subject_user_id")}, {"_id": 0, "full_name": 1}) or {}
        names = {"subject": str(subject.get("full_name") or "Signer")}
    signers = [{"role": role, "routing_order": order, "name": names.get(role, "Barn countersigner")}
               for order, role in enumerate(roles, start=1)]
    try:
        await asyncio.to_thread(envelopes.render_pdf, title=str(request.get("display_name") or "Agreement"),
                                text=text_row["text"], reference=texts.reference(text_row), signers=signers,
                                cover=envelopes.amendment_cover(block))
    except envelopes.SendRefused as refused:
        message = SIGNER_PRINT_REFUSED if signer else PRINT_REFUSED.get(refused.code, refused.message)
        raise HTTPException(422, {"code": refused.code, "message": message})


PRINT_REFUSED = {
    "agreement_text_too_large": "With its cover page, this agreement would be too long to send. Say what changes more "
                                "briefly, or send a new agreement instead.",
}
SIGNER_PRINT_REFUSED = ("This change can't be approved: its updated agreement couldn't be prepared for signing. You can "
                        "decline it, or ask the barn to propose it again.")


TEXT_NOT_CURRENT = "text_not_current"


def _text_refused(status: int, message: str) -> HTTPException:
    """A refusal about the stored text proposed: its code tells the staff screen to read the stored texts again."""
    return HTTPException(status, {"code": TEXT_NOT_CURRENT, "message": message})


async def propose(db, *, request: Dict[str, Any], user: Dict[str, Any], text_version_id: str, text_sha256: str,
                  effective_from: Any, effects: Any, today: Optional[str] = None) -> Dict[str, Any]:
    signed, acceptors = await _may_propose(db, request, user)
    try:
        row = await texts.get(db, barn_id=request["barn_id"], version_id=str(text_version_id or ""))
    except texts.AgreementTextError as error:   # a stored text failing its own check is about the text too
        raise _text_refused(409, error.message)
    if not row or row.get("template_id") != request.get("template_id"):
        raise _text_refused(404, "That stored text of this agreement was not found.")
    if row.get("sha256") != text_sha256:
        raise _text_refused(409, "That is not the text you reviewed. Reload it and propose again.")
    if row["version"] <= signed["version"]:
        raise _text_refused(409, f"This agreement was signed on version {signed['version']}. Propose a newer text.")
    # Send takes only the newest stored text (routes/docusign_sending.py), so a proposal names it: an older one's draft
    # could never be sent.
    try:
        newest = await texts.latest(db, barn_id=request["barn_id"], template_id=request["template_id"])
    except texts.AgreementTextError as error:
        raise _text_refused(409, error.message)
    if not newest or newest["id"] != row["id"]:
        raise _text_refused(409, f"The newest stored text of this agreement is version "
                                 f"{(newest or {}).get('version')}. Propose that one.")
    await _ensure_indexes(db)
    record = await record_for(db, request)
    if record:
        await ensure_drafts(db, request, record)
        record = await _settle_approvals(db, request, record)
    # Checked once the record is settled: an amendment of this request signed meanwhile makes the proposal stale.
    await _require_newest(db, request, "proposal")
    # A minor's deciders are worked out again every time (deciders), so the record's acceptors are brought up to date.
    before = {**record, "acceptor_ids": acceptors} if record and by_guardians(request) else \
        record or _baseline(request, signed, acceptors)
    terms = {"before_text_version_id": signed["version_id"], "before_text_sha256": signed["sha256"],
             "text_version_id": row["id"], "text_version": row["version"], "text_sha256": row["sha256"],
             "effects": _tidy_effects(effects)}
    after = al.propose(SUBJECT, before, by=barn_side(request["barn_id"]), terms=terms, effective_from=effective_from,
                       today=today)
    committed = after["versions"][-1]
    # What would print, checked before the proposal is saved (the lead's review of #2009).
    await _check_printable(db, request, number=committed["number"], text_row=row,
                           effective_from=committed["effective_from"], effects=terms["effects"], signed=signed)
    committed["proposed_by_user_id"] = user.get("id")
    if record:
        # What is answered is the version this request committed, whatever happens to it before the save re-reads.
        return await al.save(db, COLLECTION, record, after), dict(committed)
    try:
        await db[COLLECTION].insert_one(dict(after))
    except DuplicateKeyError:   # another proposal started this record at the same moment
        raise HTTPException(409, "This agreement changed. Reload it and try again.")
    return after, dict(committed)


async def withdraw(db, *, request: Dict[str, Any], number: int) -> Dict[str, Any]:
    record = await record_for(db, request)
    if not record:
        raise HTTPException(404, "No amendment of this agreement was found.")
    return await al.save(db, COLLECTION, record, al.withdraw(record, number, by=barn_side(request["barn_id"])))


def changed_lines(before: str, after: str) -> Optional[List[Dict[str, str]]]:
    """Each line removed or added, a changed line as one entry with both. None for texts too long to compare line by
    line (DIFF_CELLS_MAX) or with more changed lines than CHANGED_LINES_MAX, so a list is never shown cut short: the
    signer still reads both texts whole."""
    old, new = before.splitlines(), after.splitlines()
    if len(old) * len(new) > DIFF_CELLS_MAX:
        return None
    out: List[Dict[str, str]] = []
    for op, a1, a2, b1, b2 in difflib.SequenceMatcher(a=old, b=new, autojunk=False).get_opcodes():
        if op == "equal":
            continue
        removed, added = old[a1:a2], new[b1:b2]
        for i in range(max(len(removed), len(added))):
            entry = {}
            if i < len(removed):
                entry["removed"] = removed[i]
            if i < len(added):
                entry["added"] = added[i]
            out.append(entry)
    return out if len(out) <= CHANGED_LINES_MAX else None


NOTHING_WAITING = "Nothing is waiting for your decision."


async def _decides(db, request: Dict[str, Any], record: Optional[Dict[str, Any]], user: Dict[str, Any]) -> bool:
    """Whether this person decides changes to this agreement now: its signer, as stored, or for a minor's agreement one
    of its deciding guardians, worked out now and never from the stored acceptors (the lead's option A)."""
    if not record or not user.get("id"):
        return False
    if by_guardians(request):
        return user["id"] in await _deciders_or_none(db, request)
    return user["id"] in (record.get("acceptor_ids") or [])


async def pending_for_signer(db, *, request: Dict[str, Any], user: Dict[str, Any]) -> Dict[str, Any]:
    record = await record_for(db, request)
    if not await _decides(db, request, record, user):
        raise HTTPException(404, NOTHING_WAITING)
    await ensure_drafts(db, request, record)
    pending = next((v for v in record.get("versions") or [] if v.get("status") == al.PROPOSED), None)
    if not pending:
        raise HTTPException(404, "Nothing is waiting for your decision.")
    terms = pending["terms"]
    old = await _text(db, request["barn_id"], terms["before_text_version_id"])
    new = await _text(db, request["barn_id"], terms["text_version_id"])
    if not old or not new or old["sha256"] != terms["before_text_sha256"] or new["sha256"] != terms["text_sha256"]:
        raise HTTPException(409, "The texts of this amendment can't be read just now, so it can't be decided.")
    from core import docusign_envelopes as envelopes
    return {"agreement_id": record["id"], "request_id": request["id"], "number": pending["number"],
            # A guardian decides a minor's agreement: the card says so, and that the first decision counts.
            "by_guardian": by_guardians(request),
            # FD-2026-09-20-21: a screen presents signing as live only when sending is live.
            "signing_live": envelopes.mode() == "live",
            # An approval is refused once its date has passed (agreement_lifecycle.decide); a decline is still taken.
            "approvable": pending["effective_from"] >= utc_today(),
            "effective_from": pending["effective_from"], "effective_from_actual": pending.get("effective_from_actual"),
            "effects": terms["effects"], "proposed_at": pending.get("proposed_at"), "terms_hash": pending["terms_hash"],
            "before": {"version": old["version"], "version_id": old["id"], "sha256": old["sha256"],
                       "text": old["text"]},
            "after": {"version": new["version"], "version_id": new["id"], "sha256": new["sha256"],
                      "text": new["text"]},
            "changed_lines": changed_lines(old["text"], new["text"])}


async def waiting_for(db, *, user: Dict[str, Any], requests: List[Dict[str, Any]]) -> Dict[str, Dict[str, int]]:
    """For My Documents (PR B): the requests among ``requests`` (the active barn's, which the signer's routes read)
    whose amendment waits for this person's decision, each with the version waiting: one they signed, or a minor's
    agreement they decide as a guardian now (never the minor: deciders leaves them out)."""
    me = str(user.get("id") or "")
    if not me:
        return {}
    own = [r for r in requests if not r.get("guardian_envelope_of")]
    signed = [r for r in own if not by_guardians(r) and str(r.get("subject_user_id") or "") == me]
    guarded = {r["id"]: r for r in own if by_guardians(r)}
    out: Dict[str, Dict[str, int]] = {}
    for rows, mine_only in ((signed, True), (list(guarded.values()), False)):
        by_barn: Dict[str, List[str]] = {}
        for row in rows:
            by_barn.setdefault(row["barn_id"], []).append(row["id"])
        for barn_id, ids in by_barn.items():
            query = {"barn_id": barn_id, "subject_id": {"$in": ids}, "versions.status": al.PROPOSED,
                     **({"acceptor_ids": me} if mine_only else {})}
            async for record in db[COLLECTION].find(query, {"_id": 0}):
                pending = next((v for v in record.get("versions") or [] if v.get("status") == al.PROPOSED), None)
                if pending and (mine_only or await _decides(db, guarded[record["subject_id"]], record, user)):
                    out[record["subject_id"]] = {"number": pending["number"]}
    return out


GUARDIAN_WAITING_MAX = 100   # as many as My Documents lists of its own


async def guardian_waiting_requests(db, *, user: Dict[str, Any], barn_id: str, listed_ids: List[str],
                                    document: Optional[str] = None) -> List[Dict[str, Any]]:
    """For My Documents: this barn's minor's agreements with a change waiting for this person as one of its deciding
    guardians now, which their list doesn't hold already, since the request doesn't name them (a guardian only linked to
    the student; Q1 on #1701). Listed only while the change waits for them: the notice's link then opens it.

    ``document``, the one a notice's link names (?document=), is read first, with the same checks, so the cap never
    leaves it out (CodeRabbit 4971749790 on #2095)."""
    if not user.get("id"):
        return []
    out, skip = [], [i for i in listed_ids if i]

    async def waits_for_them(record: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        request = await db[DOCUMENT_REQUESTS_COLLECTION].find_one(
            {"id": record["subject_id"], "barn_id": barn_id, "guardian_envelope_of": {"$exists": False}}, {"_id": 0})
        return request if request and by_guardians(request) and await _decides(db, request, record, user) else None
    if document and document not in skip:
        named = await db[COLLECTION].find_one({"barn_id": barn_id, "versions.status": al.PROPOSED,
                                               "subject_id": document}, {"_id": 0})
        request = await waits_for_them(named) if named else None
        if request:
            out.append(request)
        skip.append(document)
    if len(out) >= GUARDIAN_WAITING_MAX:
        return out
    pending = db[COLLECTION].find({"barn_id": barn_id, "versions.status": al.PROPOSED,
                                   "subject_id": {"$nin": skip}}, {"_id": 0})
    # The cap counts what is found for this person, never the records read: other proposals waiting in the barn
    # (an adult's, another student's) never hide theirs (CodeRabbit on #2095).
    async for record in pending:
        request = await waits_for_them(record)
        if request:
            out.append(request)
            if len(out) >= GUARDIAN_WAITING_MAX:
                break
    return out


def _draft(request: Dict[str, Any], record: Dict[str, Any], version: Dict[str, Any],
           signed: Dict[str, Any], signed_on: Optional[str]) -> Dict[str, Any]:
    now = _now()
    return {**{k: request.get(k) for k in CARRIED if k in request},
            # A minor's: the guard scope and policy of its template's version when the change was approved, not the
            # ones carried from the agreement it amends (the lead's option A; draft_guard, set by decide).
            **(version.get("draft_guard") or {}),
            "id": version["new_request_id"], "signed_user_ids": [], "signed_count": 0,
            "provider_envelope_id": None, "status": "draft", "local_status": "draft",
            "requested_by_user_id": version.get("proposed_by_user_id"), "created_at": now, "updated_at": now,
            # None for a minor's too: send checks each guardian again before their copy goes, and completion checks the
            # one whose copy counts (guardian_envelopes._still_verified), so no state taken now is relied on.
            "expires_at": None, "note_present": False, "guardian_guard_state_token": None,
            "amends_request_id": request["id"],
            "amendment": {"agreement_id": record["id"], "number": version["number"],
                          # the first request of the chain: an amendment of an amendment names it too
                          "original_request_id": (request.get("amendment") or {}).get("original_request_id")
                          or request["id"],
                          "text_version_id": version["terms"]["text_version_id"],
                          "text_version": version["terms"]["text_version"],
                          "effective_from": version["effective_from"],
                          # For the envelope's cover page (docusign_envelopes.amendment_cover): what it amends, and
                          # what changes, as approved.
                          "amends": {"request_id": request["id"], "display_name": request.get("display_name"),
                                     "text_version": signed.get("version"),
                                     "signed_on": signed_on},
                          "effects": (version.get("terms") or {}).get("effects"),
                          "decided_by": DECIDED_BY_GUARDIANS if by_guardians(request) else DECIDED_BY_SIGNER}}


def docusign_signing_day(request: Dict[str, Any], counted_copy: Optional[Dict[str, Any]] = None) -> Optional[str]:
    """The UTC day DocuSign says the request was signed: its completion's own status time, as the webhook recorded it
    (webhook_last_applied). None when DocuSign gave none: the time we heard isn't the day it was signed (the lead's
    review of #2009, point 4). A minor's: the same, read from the guardian copy that counted (the lead's point 2), never
    from the consent's time, which falls back to when the callback was heard (CodeRabbit on #2095). signing_day reads
    that copy."""
    if by_guardians(request):
        return _completion_day(counted_copy) if counted_copy else None
    return _completion_day(request)


def _completion_day(row: Dict[str, Any]) -> Optional[str]:
    applied = row.get("webhook_last_applied")
    if not isinstance(applied, dict):
        # The webhook without its gate records no observation: its completion write stores DocuSign's status time in
        # provider_status_changed_at, and None when DocuSign gave none (CodeRabbit on #2012, 4928719592).
        if row.get("local_status") == "completed" and row.get("provider_status_changed_at"):
            return _utc_day(row["provider_status_changed_at"])
        return None
    if applied.get("status") != "completed" or not applied.get("changed_at"):
        return None
    return _utc_day(applied["changed_at"])


async def signing_day(db, request: Dict[str, Any]) -> Optional[str]:
    """docusign_signing_day, a minor's read from the guardian copy whose signature counted."""
    counted = None
    if by_guardians(request) and _consent(request).get("row_id"):
        counted = await db[DOCUMENT_REQUESTS_COLLECTION].find_one(
            {"id": _consent(request)["row_id"], "barn_id": request["barn_id"]},
            {"_id": 0, "local_status": 1, "webhook_last_applied": 1, "provider_status_changed_at": 1})
    return docusign_signing_day(request, counted)


async def _put_draft(db, draft: Dict[str, Any]) -> None:
    """Write the draft once: written again (a retry, a read that reconciles), it is left as it is. Two writes racing
    both upsert; the unique index lets only one insert, and MongoDB (4.2 and later) retries the other's upsert as an
    update itself, since its filter is the index's keys, so it finds the draft and changes nothing."""
    await _ensure_indexes(db)
    await db[DOCUMENT_REQUESTS_COLLECTION].update_one({"id": draft["id"], "barn_id": draft["barn_id"]},
                                                      {"$setOnInsert": draft}, upsert=True)


async def settle_for_reading(db, request: Dict[str, Any], record: Dict[str, Any]) -> Dict[str, Any]:
    """What a read shows: a draft not written yet is written, an approval whose draft ended unsigned is lapsed, and one
    whose draft is signed has its actual effective date."""
    await ensure_drafts(db, request, record)
    record, _ = await _settle(db, request, record)
    return record


async def ensure_drafts(db, request: Dict[str, Any], record: Dict[str, Any]) -> None:
    """The approval is recorded first, naming its draft; the draft follows. One that wasn't written then (a failed
    write, a save whose re-read failed) is written by the next read, once."""
    signed = None
    for version in record.get("versions") or []:
        draft_id = version.get("new_request_id")
        if version.get("status") != al.ACCEPTED or not draft_id:
            continue
        if not await db[DOCUMENT_REQUESTS_COLLECTION].find_one({"id": draft_id, "barn_id": request["barn_id"]}, {"_id": 1}):
            signed = signed or await _require_signed_text(db, request)
            await _put_draft(db, _draft(request, record, version, signed, await signing_day(db, request)))


async def decide(db, *, request: Dict[str, Any], user: Dict[str, Any], number: int, accept: bool,
                 terms_hash: Optional[str], today: Optional[str] = None) -> Dict[str, Any]:
    record = await record_for(db, request)
    if not record:
        raise HTTPException(404, NOTHING_WAITING)
    # Checked again now, not only when it was proposed, and before anything is saved (the lead's option A, correction
    # 2): the decider is still a valid signer of this agreement today, and it is still the newest signed one of its
    # chain. A minor's deciders are worked out again (deciders); the first decision of any of them counts.
    seen = record
    if by_guardians(request):
        try:
            now_deciding = (await deciders(db, request, deciding=True))["deciders"]
        except HTTPException as refused:
            # The student now reads as an adult: said so to one of their guardians, as it is to an adult signer, and to
            # nobody else, who gets the same 404 as for anything not waiting for them (CodeRabbit on #2095).
            if refused.status_code == 409 and await _guardian_of(db, request, str(user.get("id") or "")):
                raise
            raise HTTPException(404, NOTHING_WAITING)
        except PyMongoError as error:   # who decides can't be read now: nobody decides (7823962284)
            logger.warning("agreement amendment: who decides a change to request %s wasn't read (%s)",
                           request.get("id"), type(error).__name__)
            raise HTTPException(404, NOTHING_WAITING)
        if user.get("id") not in now_deciding:
            raise HTTPException(404, NOTHING_WAITING)
        seen = {**record, "acceptor_ids": now_deciding}
    else:
        if user.get("id") not in (record.get("acceptor_ids") or []):
            raise HTTPException(404, NOTHING_WAITING)
        if await _needs_guardian_today(db, request):
            raise HTTPException(409, "This change can't be decided here any more: signing for this account now needs a "
                                     "guardian. The barn will send a fresh agreement instead.")
    await _require_newest(db, request, "decision")
    # Approving is what amends it, so never once the agreement was voided (void_draft; any other status is decided as
    # before), nor while its own copy isn't verified, as for a proposal: it was proposed before copies were checked, say.
    if accept:
        if request.get("local_status") == "voided":
            raise HTTPException(409, DECISION_NOT_SAVED)
        await _require_verified_copy(db, request)
    after = al.decide(seen, number, by=user["id"], accept=bool(accept), terms_hash_seen=terms_hash, today=today)
    if not accept:
        return {"record": await al.save(db, COLLECTION, record, after), "new_request_id": None}
    version = next(v for v in after["versions"] if v["number"] == number)
    # Checked again before the approval is saved: what the draft would print, on the text approved (a proposal stored
    # before this check, or a page limit the cover now overruns, is refused here with nothing written).
    try:
        text_row = await texts.get(db, barn_id=request["barn_id"], version_id=str(version["terms"]["text_version_id"]))
    except texts.AgreementTextError:   # a stored text failing its own check can't be the one approved either
        text_row = None
    if not text_row:
        raise HTTPException(409, "The proposed text of this change can't be found any more, so it can't be approved. "
                                 "The barn will propose it again.")
    signed = await _require_signed_text(db, request)
    await _check_printable(db, request, number=number, text_row=text_row, effective_from=version["effective_from"],
                           effects=version["terms"].get("effects"), signed=signed, signer=True)
    if by_guardians(request):
        version["draft_guard"] = await _draft_guard(db, request)
    version["new_request_id"] = f"doc_req_{uuid.uuid4().hex[:24]}"
    # The approval is saved first, naming its draft; the draft is then written once. If that write fails, the next read
    # writes it (ensure_drafts), so an approval never stays without its draft and a draft never exists without one.
    saved = await al.save(db, COLLECTION, record, after)
    try:
        await _put_draft(db, _draft(request, record, version, signed, await signing_day(db, request)))
    except PyMongoError:
        logger.warning("agreement amendment %s/%s: draft not written; the next read writes it", record["id"], number)
    return {"record": saved, "new_request_id": version["new_request_id"]}


async def _draft_guard(db, request: Dict[str, Any]) -> Dict[str, str]:
    """The guardian guard's scope and policy for a minor's draft: its template's current version, as request create
    builds them (routes/document_signatures), so the guard reads the consents given for what is sent now."""
    template = await db.document_templates.find_one({"id": request.get("template_id"), "barn_id": request["barn_id"]},
                                                    {"_id": 0, "version": 1, "document_type": 1})
    if not template:
        raise HTTPException(409, "This agreement's template can't be found any more, so the change can't be approved. "
                                 "The barn will send a new agreement instead.")
    number = template.get("version") or 1
    kind = template.get("document_type") or request.get("document_type")
    return {"guardian_guard_scope_reference": f"document_template:{request['template_id']}:v{number}",
            "guardian_guard_policy_version": f"{kind}-v{number}"}


async def say_held(db, request: Dict[str, Any], record: Optional[Dict[str, Any]], shown: Dict[str, Any]) -> None:
    """For the staff read: each version says where its signed copy stands while the change waits for it (``held``)."""
    of = {v.get("number"): v for v in (record or {}).get("versions") or []}
    for row in shown["versions"]:
        row["held"] = await _held(db, request, of[row["number"]])


# What a change's signer, or a minor's guardians, read on its own card in My Documents (annotate_changes).
CHANGE_LAPSED = "lapsed"


async def _reads_where_it_stands(db, draft: Dict[str, Any], user: Dict[str, Any]) -> bool:
    """Whether this person, whose My Documents lists a change's card, also reads there that it isn't in effect: the
    person who signed it, or for a minor's a guardian whose link to the student is current. Never the minor, who signs
    none of a minor's."""
    from routes.document_signatures import _student_account_ids
    me = str(user.get("id") or "")
    if not me:
        return False
    if not by_guardians(draft):
        return me == str(draft.get("subject_user_id") or "")
    scope = {"barn_id": draft["barn_id"]}
    student = await db.student_profiles.find_one({"id": draft.get("subject_student_profile_id"), **scope}, {"_id": 0})
    if not student or me in _student_account_ids(student) | {str(draft.get("subject_user_id") or "")}:
        return False
    # A link with no barn of its own counts here: this only says where a change stands. The guardian guard, which lets a
    # guardian sign, asks such a link for proof of its barn (minor_safety).
    return bool(await db.guardian_links.find_one(
        {"student_profile_id": student["id"], "guardian_user_id": me, "status": "active",
         "barn_id": {"$in": [draft["barn_id"], None]}}, {"_id": 1}))


async def annotate_changes(db, *, documents: List[Dict[str, Any]], requests: List[Dict[str, Any]],
                           user: Dict[str, Any]) -> None:
    """My Documents, with signed copies being checked (FF-30-R006): a change that was signed and isn't in effect says so
    to its readers (_reads_where_it_stands): "checking" or "not_checked", or "lapsed" once staff ended it because its
    copy could not be checked (``signed_change``). One in effect says nothing."""
    from core import docusign_signed_copies as copies
    from core import signed_copy_readers as readers
    if not copies.enabled():
        return
    listed = {d.get("id") for d in documents if d.get("kind") == "document_request"}
    drafts = {r["id"]: r for r in requests if r.get("id") in listed and r.get("amends_request_id")
              and not r.get("guardian_envelope_of") and r.get("local_status") in (SIGNED, "voided")}
    waiting = await not_in_effect(db, list(drafts.values()))
    for doc in documents:
        draft = drafts.get(doc.get("id")) if doc.get("kind") == "document_request" else None
        if not draft:
            continue
        says = waiting.get(draft["id"])
        if draft["local_status"] == "voided":
            says = CHANGE_LAPSED if await _copy_stands(db, draft) == readers.NOT_CHECKED else None
        if says and await _reads_where_it_stands(db, draft, user):
            doc["signed_change"] = says


def view(record: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """What staff see: each version, and the one waiting for a decision."""
    if not record:
        return {"agreement_id": None, "versions": [], "pending": None}
    rows = [{"number": v["number"], "status": v["status"], "effective_from": v.get("effective_from"),
             "effective_from_actual": v.get("effective_from_actual"), "signed_at": v.get("signed_at"),
             "lapsed_because": v.get("lapsed_because"),
             "text_version": (v.get("terms") or {}).get("text_version"), "effects": (v.get("terms") or {}).get("effects"),
             "proposed_at": v.get("proposed_at"), "decided_at": v.get("decided_at"),
             "new_request_id": v.get("new_request_id")} for v in record.get("versions") or []]
    return {"agreement_id": record["id"], "versions": rows,
            "pending": next((r for r in rows if r["status"] == al.PROPOSED), None)}
