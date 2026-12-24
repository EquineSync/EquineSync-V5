"""A minor's agreement goes to every verified guardian (FF-30-R006, founder
answer of 28 Oct to question 2).

"Send separate envelopes to every verified guardian. The first completed
signature completes the request, and the remaining envelopes are voided
straight away through DocuSign. Make it race-safe: if two complete at once,
keep the first by completion time and record the other as superseded, never
as a second consent. Other guardians are told at send and at completion."

Each guardian's envelope is its own row in ``document_requests``, linked by
``guardian_envelope_of`` to the request, so DocuSign status reaches it
through the existing webhook (one row per envelope) unchanged. The request
itself never carries an envelope; ``settle`` derives its outcome from the
rows after every status change:

* the winner is the completed row with the earliest completion time
  (``provider_event_at``: when the applied completion happened, the status
  time or, with no envelope summary, DocuSign's event time; never an earlier
  status time the row kept), ties broken by envelope id. The request
  records that guardian's consent with a compare-and-set that only ever
  moves to a strictly earlier completion, so concurrent settles converge;
* every other completed row is marked ``superseded``, never counted;
* every row not yet terminal is voided through DocuSign, one voider at a
  time per row (a claim), and retried on the next settle if DocuSign could
  not be reached.

A completed copy counts only while its guardian still passes the same
guardian guard as at send ("not_counted" otherwise: that guardian is told,
and staff decide if nothing else counts). If every copy ends without a
signature, the request takes the outcome (declined, else expired or voided)
and is not sent again.

Voids run after the webhook has answered. One DocuSign could not perform is
retried a few times, then by ``sweep_pending_voids`` (on every webhook
delivery, oldest first, with a back-off) up to VOID_MAX_ATTEMPTS, after which
staff are asked to void it in DocuSign; a void left "voiding" by a stopped
process is reclaimed after five minutes. Only an "invalid state" or "no such
envelope" answer from DocuSign is final, and a copy that ends on its own
needs no void.

Where the document type needs the barn's countersignature, the barn signs
first and the guardian last, so an envelope completes exactly when its
guardian signs.

A minor never signs. Each guardian is checked by the same guardian guard as
every other document action before their envelope is sent.
"""
from __future__ import annotations

import hashlib
import logging
import os
from datetime import datetime, timezone
from typing import Any, Dict, List, Mapping, Optional, Sequence

from pymongo.errors import PyMongoError

from core import docusign_envelopes as envelopes

log = logging.getLogger(__name__)

PARENT_FIELD = "guardian_envelope_of"
FANOUT_FIELD = "guardian_fanout"
CONSENT_FIELD = "guardian_consent"
# Held on the request while a send of its copies runs (routes/docusign_sending._send_to_guardians), so an amendment
# draft's void (core/agreement_amendments._void_guardian_draft) never reads "no copy out" just before one goes.
SEND_CLAIM = "guardian_send_claim"
ROLE_FIELD = "guardian_copy"          # counted | superseded | voided | open
VOID_FIELD = "guardian_void"
COUNTED, SUPERSEDED, VOIDED, OPEN, NOT_COUNTED = "counted", "superseded", "voided", "open", "not_counted"
VOID_STALE_AFTER_SECONDS = 300
VOID_RETRY_DELAYS = (0.5, 1.5)
VOID_BACKOFF_SECONDS = 60          # the sweep retries a failed void no sooner than this
VOID_MAX_ATTEMPTS = 10             # then staff are asked to void it in DocuSign
FINAL_VOID_STATES = ("voided", "not_voidable", "not_needed", "abandoned")
# A signature made while its guardian is withheld isn't consent (the lead's ruling on #2117, 7882430142): a completed
# copy checked while the reports couldn't be read is marked here, and settled again by the sweep once they can be.
WITHHELD_CHECK = "guardian_withheld_check"
WITHHELD_VOID = "guardian_withheld"   # guardian_void.why: a withheld guardian's copy a retry found still open
WITHHELD_VOID_REASON = "This copy is no longer needed."   # DocuSign shows it to the recipient: it says nothing more
# A withheld guardian's copy voided as such: it never ends the request by itself (the independent review of round 6 on
# #2117, finding 2). The request stays open, so the copies still to go to the other guardians go, as for an abandoned
# void of that copy (round 5, finding 4); it reads as staff ended it only when they did.
WITHHELD_VOIDED = {"local_status": "voided", f"{VOID_FIELD}.why": WITHHELD_VOID}
# Such a copy is never counted as sent: once its guardian is a verified guardian again, a send gives them a new copy,
# on a new envelope, in its place. The voided copy's envelope is kept here (the independent review of round 7 on
# #2117, finding 1).
COPY_HISTORY = "guardian_copy_history"
TERMINAL = frozenset({"completed", "declined", "voided", "expired"})
# For staff only: a guardian request staff must look at (a signature that can't count, a copy DocuSign never voided).
# Never on a guardian's own page, which lists its fields (routes/document_signatures._owner_document_projection), and
# shown in paperwork review whatever the request's state (core/paperwork_review). Unlike guardian_attention it never
# ends the request. provider_attention, which the guardians' own page shows, is never set here (the independent review
# of round 6 on #2117, finding 3). It holds every reason staff are asked to look (a set, so none hides another), and
# each is taken off once it is resolved (the independent review of round 7, finding 4):
#   signature_not_counted   a signature that can't count, while none counts: off once a consent counts;
#   void_abandoned          a void DocuSign never did: off once no copy whose void was abandoned is open;
#   no_copy_open            no copy is open, none counted, and a withheld guardian's was voided as such: off once a
#                           consent counts or a new copy goes.
STAFF_FLAG = "guardian_staff_attention"
# What staff are told of a guardian request's copies. Never shown to a staff reader who is a guardian on the request,
# or of its student (any link): set as a withheld guardian signs, it would tell her she is withheld (the independent
# review of round 7 on #2117, finding 6). The safer of the two readings: no need to know who is withheld to hide it.
STAFF_ONLY_FIELDS = (STAFF_FLAG, "guardian_attention")
NOTICE_CATEGORY = "account"
NOTICE_LINK = "/owner-portal"


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def child_id(parent_id: str, guardian_user_id: str) -> str:
    return f"{parent_id}-g-{hashlib.sha256(guardian_user_id.encode()).hexdigest()[:12]}"


def child_row(parent: Dict[str, Any], guardian_user_id: str, signer_ids: List[str]) -> Dict[str, Any]:
    # An amendment's draft gives each copy its `amendment` block, so every copy prints the change's cover page
    # (docusign_envelopes.amendment_cover). Never `amends_request_id`: a copy completing isn't the amendment signed.
    keep = ("barn_id", "template_id", "document_type", "display_name", "workflow_kind", "provider",
            "subject_user_id", "subject_student_profile_id", "minor_status", "launch_behavior", "expires_at",
            "guardian_guard_workflow", "guardian_guard_scope_reference", "guardian_guard_policy_version")
    now = _now()
    amendment = {"amendment": parent["amendment"]} if parent.get("amendment") else {}
    return {**{k: parent.get(k) for k in keep}, **amendment, "id": child_id(parent["id"], guardian_user_id),
            PARENT_FIELD: parent["id"], "guardian_user_id": guardian_user_id,
            "signer_roles": ["facility_countersigner", "guardian"] if len(signer_ids) > 1 else ["guardian"],
            "required_signer_user_ids": signer_ids, "required_signer_count": len(signer_ids),
            "signed_user_ids": [], "signed_count": 0, "provider_envelope_id": None,
            "status": "draft", "local_status": "draft", "requested_by_user_id": parent.get("requested_by_user_id"),
            "created_at": now, "updated_at": now, ROLE_FIELD: OPEN}


async def students_guarded_by(db, user: Optional[Dict[str, Any]]) -> set:
    """The student profiles this account is a guardian of, by any guardian link, whatever its state."""
    from core.minor_safety import GUARDIAN_LINK_COLLECTION
    uid = str((user or {}).get("id") or "")
    if not uid:
        return set()
    rows = await db[GUARDIAN_LINK_COLLECTION].find({"guardian_user_id": uid},
                                                   {"_id": 0, "student_profile_id": 1}).to_list(None)
    return {str(r["student_profile_id"]) for r in rows if r.get("student_profile_id")}


def without_staff_flags(shown: Dict[str, Any], doc: Dict[str, Any], user: Optional[Dict[str, Any]],
                        guarded: set) -> Dict[str, Any]:
    """``shown`` (a staff read of ``doc``) without STAFF_ONLY_FIELDS when its reader is a guardian on the request (named
    on it, or one its copies were for) or of its student (``guarded``, students_guarded_by)."""
    uid = str((user or {}).get("id") or "")
    fan = doc.get(FANOUT_FIELD) or {}
    on_it = {str(u) for u in [*(doc.get("required_signer_user_ids") or []), *(fan.get("guardian_user_ids") or []),
                              *(fan.get("sent_user_ids") or [])]}
    if uid and (uid in on_it or str(doc.get("subject_student_profile_id") or "") in guarded):
        return {k: v for k, v in shown.items() if k not in STAFF_ONLY_FIELDS}
    return shown


def copy_summary(parent: Dict[str, Any]) -> Optional[Dict[str, int]]:
    """How many of the guardians the last send was for got a copy, and how
    many did not: counts only, never who, for barn management's request list.
    None for a request that was never sent to guardians. Sending the request
    again (fan_out) sends only the copies still missing."""
    fanout = parent.get(FANOUT_FIELD) or {}
    guardians = [str(g) for g in fanout.get("guardian_user_ids") or []]
    if not guardians:
        return None
    sent = {str(g) for g in fanout.get("sent_user_ids") or []}
    return {"sent": sum(1 for g in guardians if g in sent), "not_sent": sum(1 for g in guardians if g not in sent)}


async def _notify(db, *, user_ids: List[str], parent: Dict[str, Any], event: str, title: str, summary: str) -> None:
    """In-app notices, once per person and event (deterministic ids). Never to a guardian withheld from notices about
    this student by a protected report (HLF-115, C48: safeguarding.guardian_notice_exceptions), whatever writes the
    notice: a send, the lookup of an earlier attempt, or settlement, which reads the copy holders from the stored copies
    (CodeRabbit on #2095: 4971749814, and its review of b5f13014). When those reports can't be read, nobody is told,
    and that is logged: a notice can be read later elsewhere, one sent to a withheld guardian can't be taken back."""
    wanted = list(dict.fromkeys(u for u in user_ids if u))
    if not wanted:
        return
    from core import safeguarding
    try:
        withheld = {str(g) for g in await safeguarding.guardian_notice_exceptions(
            db, parent.get("subject_student_profile_id")) if g}
    except PyMongoError as error:
        log.warning("guardian copies of request %s: who is withheld from notices wasn't read (%s), so nobody is told "
                    "(%s)", parent.get("id"), type(error).__name__, event)
        return
    now = _now()
    from core import in_app_notices  # C47: the one in-app notice writer (call time)
    # Nor a routed copy: a recipient who is a minor has copies routed to their own guardians, and routing reads the
    # withholding for that minor's profile only, never this student's (CodeRabbit's review 6422230838 on #2117).
    with in_app_notices.excluding_guardians(withheld):
        for uid in wanted:
            if str(uid) in withheld:
                continue
            notice_id = "ntf_" + hashlib.sha256(f"{parent['id']}|{event}|{uid}".encode()).hexdigest()[:32]
            await in_app_notices.update_one(db, {"id": notice_id}, {"$setOnInsert": {
                "id": notice_id, "user_id": uid, "event_id": parent["id"], "event_type": f"document_request.{event}",
                "category": NOTICE_CATEGORY, "title": title[:200], "summary": summary[:300], "link": NOTICE_LINK,
                "task_id": None, "subject_horse_ids": [], "occurred_at": now, "read_at": None, "created_at": now}},
                upsert=True)


class Stopped(envelopes.SendRefused):
    """The request itself may not be sent now, so no copy goes, not only this one."""


async def _open_for_copies(db, collection: str, parent: Dict[str, Any]) -> None:
    """A copy goes only while its request may be sent: never once it is voided, nor while a void of it is under way
    (an amendment draft's void holds it, core/agreement_amendments._void_guardian_draft; a claim older than
    VOID_CLAIM_SECONDS is one that never finished, as routes/docusign_sending._claim_for_copies reads it). Raises
    Stopped otherwise, and when the request can't be read: nothing is posted unchecked, and a copy's attempt written
    ahead is taken back (docusign_envelopes.send), so a retry goes at once (CodeRabbit 4986753185 on #2117)."""
    from datetime import timedelta
    from core import agreement_amendments as amendments
    try:
        current = await db[collection].find_one({"id": parent["id"], "barn_id": parent["barn_id"]},
                                                {"_id": 0, "local_status": 1, amendments.VOID_CLAIM: 1}) or {}
    except PyMongoError as error:
        log.warning("guardian copies of request %s: the request wasn't read before a copy went (%s), so no "
                    "further copy is sent", parent.get("id"), type(error).__name__)
        raise Stopped(503, "request_not_checked", "This agreement couldn't be checked just now, so no further copy was "
                                                  "sent. Try again: nothing is sent twice.")
    if current.get("local_status") == "voided":
        raise Stopped(409, "request_voided", "This agreement was voided, so it can't be sent.")
    stale = (datetime.now(timezone.utc) - timedelta(seconds=amendments.VOID_CLAIM_SECONDS)).isoformat()
    if str((current.get(amendments.VOID_CLAIM) or {}).get("at") or "") >= stale:
        raise Stopped(409, "send_in_progress",
                      "This agreement is being sent or voided just now. Check again in a few minutes.")


def _withheld_voided(row: Dict[str, Any]) -> bool:
    return row.get("local_status") == "voided" and (row.get(VOID_FIELD) or {}).get("why") == WITHHELD_VOID


def copies_out(rows: List[Dict[str, Any]]) -> bool:
    """Whether any of these copies is out: open at DocuSign, or with a send that may have reached it. A copy row that
    never went (no envelope, no such send) isn't."""
    return any((r.get("provider_envelope_id") and r.get("local_status") not in TERMINAL)
               or (r.get(envelopes.SEND_FIELD) or {}).get("uncertain") for r in rows)


async def _renew_withheld_voided(db, collection: str, row: Dict[str, Any]) -> None:
    """A copy voided as a withheld guardian's, about to be sent again to that guardian (verified now): replaced by
    ``row``, a new copy, which keeps the voided copy's envelope in its history (COPY_HISTORY). Only while it is still
    that voided copy, so a send that renewed it meanwhile wins."""
    old = await db[collection].find_one({"id": row["id"], "barn_id": row["barn_id"], **WITHHELD_VOIDED}, {"_id": 0})
    if not old:
        return
    history = [*(old.get(COPY_HISTORY) or []), {"envelope_id": old.get("provider_envelope_id"), "ended": "voided",
                                                "why": WITHHELD_VOID, "replaced_at": _now()}]
    await db[collection].replace_one({"id": row["id"], "barn_id": row["barn_id"], **WITHHELD_VOIDED,
                                      "provider_envelope_id": old.get("provider_envelope_id")},
                                     {**row, COPY_HISTORY: history})


async def ended(db, *, collection: str, parent: Dict[str, Any]) -> Optional[envelopes.SendRefused]:
    """Why a guardian request can't be sent again: a guardian signed it, or every copy has ended. None otherwise."""
    if parent.get(CONSENT_FIELD) or parent.get("local_status") == "completed":
        # Completed with no consent only while a signed guardian copy is being checked (FF-30-R006 F1b).
        return envelopes.SendRefused(409, "already_signed", "A guardian has already signed this agreement.")
    live = await db[collection].count_documents({PARENT_FIELD: parent["id"], "barn_id": parent["barn_id"],
                                                 "local_status": {"$nin": sorted(TERMINAL)}})
    if parent.get(FANOUT_FIELD) and (parent.get("guardian_attention") or parent.get("local_status") in TERMINAL
                                     or (not live and await db[collection].count_documents(
                                         {PARENT_FIELD: parent["id"], "barn_id": parent["barn_id"],
                                          "$nor": [WITHHELD_VOIDED]}))):
        return envelopes.SendRefused(409, "copies_ended",
                                     "Every guardian's copy has ended without a signature that counts. "
                                     "Create a new request to send it again.")
    return None


async def fan_out(db, *, collection: str, parent: Dict[str, Any], guardians: List[str], countersigner: Optional[Dict[str, str]],
                  title: str, text_row: Dict[str, Any], send_mode: str, extra_update: Dict[str, Any],
                  env: Optional[Mapping[str, str]] = None,
                  new_envelope_refused: Optional[envelopes.SendRefused] = None,
                  lookup_only: Sequence[str] = (),
                  horse_name: Optional[str] = None) -> Dict[str, Any]:
    """Send one envelope per guardian (each idempotent through
    docusign_envelopes.send). Returns {"sent": [...], "refused": {gid: code}}.

    With ``new_envelope_refused`` (FF-30-R001 PR A) no new copy is made: only a guardian whose copy an earlier attempt
    may already have sent is looked for (docusign_envelopes.send), and nobody else is given a copy row. A copy that
    went and has since ended is then neither sent again nor counted as sent: nothing is caught up from it.

    A stored copy with an attempt that may have reached DocuSign and no envelope recorded is looked up whatever its
    guardian's standing now (CodeRabbit on #2095: 4971749794, 4971749796, 4971749807): the copies of ``lookup_only``,
    guardians not verified now (withheld, refused by the guard, or not checkable), and of a guardian here whose account
    can't sign now. Found, it is recorded; none there, its attempt is settled. It is never sent anew, and never
    announced to its guardian as sent: only ``guardians`` whose account can sign are. Found ended, it is settled as any
    copy is, so a guardian who lost standing since and whose copy is found signed is told it can't count, as the
    webhook would tell them (CodeRabbit 4986753198 on #2117; never a guardian withheld, whom _notify leaves out). A
    withheld guardian's copy found still open is voided at DocuSign: a signature they make now isn't consent (the
    lead's ruling on #2117, settle).


    ``horse_name``: the horse the request's emergency veterinary care authorization is for, read from the request (a copy
    names no horse: child_row), so every copy prints it (core/emergency_vet_form.send_binding)."""
    refusal = await ended(db, collection=collection, parent=parent)
    if refusal:
        raise refusal
    rows, sent, new, raced, refused, errors, missing, went_ended = [], [], [], [], {}, {}, [], []
    for gid in guardians:
        # A guardian whose copy already went counts as sent, however their account has changed since: their copy
        # is never sent again, so checking them again could only miscount it as not sent.
        earlier = await db[collection].find_one({"id": child_id(parent["id"], gid), "barn_id": parent["barn_id"]},
                                                {"_id": 0, "provider_envelope_id": 1, "local_status": 1,
                                                 f"{VOID_FIELD}.why": 1})
        # Never one voided as a withheld guardian's: it is missing, and goes again once they are verified (COPY_HISTORY).
        if (earlier or {}).get("provider_envelope_id") and not _withheld_voided(earlier):
            if new_envelope_refused is None or earlier.get("local_status") not in TERMINAL:
                sent.append(gid)
            else:
                # It went, but has ended: nothing to catch up from, though once the request is written it is recorded
                # (and counted) as having gone, never as not sent.
                went_ended.append(gid)
        else:
            missing.append(gid)
    if new_envelope_refused is not None:
        for gid in list(missing):
            earlier = await db[collection].find_one({"id": child_id(parent["id"], gid), "barn_id": parent["barn_id"]},
                                                    {"_id": 0, f"{envelopes.SEND_FIELD}.uncertain": 1})
            if not ((earlier or {}).get(envelopes.SEND_FIELD) or {}).get("uncertain"):
                missing.remove(gid)
                refused[gid] = new_envelope_refused.code
                errors[gid] = new_envelope_refused
    # Copies that already went say what this agreement is: their mode and text (each copy records both when sent),
    # even when the request's own record never got written (a send that stopped before recording itself), and
    # whoever they went to, including a guardian who no longer passes the guardian check.
    from core import agreement_text_receipts as receipts

    async def copies_that_went():
        went = await db[collection].find({PARENT_FIELD: parent["id"], "barn_id": parent["barn_id"],
                                          "provider_envelope_id": {"$ne": None}},
                                         {"_id": 0, receipts.ENVELOPE_FIELD: 1, envelopes.SEND_FIELD: 1}).to_list(None)
        modes = {((row.get(envelopes.SEND_FIELD) or {}).get("sent") or {}).get("mode") for row in went} - {None}
        return went, modes, (parent.get(FANOUT_FIELD) or {}).get("mode") or (sorted(modes)[0] if modes else None)

    def disagreement(went, went_modes, mode) -> Optional[envelopes.SendRefused]:
        # Sending the rest of one agreement's copies keeps to what the first ones were: never test and live copies
        # of one agreement, and never a different text from the one the other guardians were sent. (With new copies
        # refused, nothing new is sent: a copy found is recorded with what its own attempt sent.)
        if (went_modes | ({mode} if mode else set())) - {send_mode}:
            return envelopes.SendRefused(409, "send_mode_changed",
                                         "This agreement's copies were sent in another mode (test or live), so the "
                                         "rest can't be sent from it now. A new request sends it to every verified "
                                         "guardian in the current mode.")
        versions = {str((row.get(receipts.ENVELOPE_FIELD) or {}).get("version_id")) for row in went
                    if (row.get(receipts.ENVELOPE_FIELD) or {}).get("version_id")}
        if versions and versions != {str(text_row["id"])}:
            return envelopes.SendRefused(409, "agreement_text_changed",
                                         "This agreement's text has changed since its copies were sent, so the rest "
                                         "can't be sent from this request. A new request sends the current text to "
                                         "every verified guardian, so those who already received a copy get it again.")
        return None
    went, went_modes, agreement_mode = await copies_that_went()
    # Copies that disagree with what went are refused only once every unconfirmed copy is looked up below: refused
    # here, a copy that may have reached DocuSign was never looked up, and no webhook ever finds a copy with no
    # envelope id, so its signature never counted (the lead on #2117, 7882430142, change 2).
    early = disagreement(went, went_modes, agreement_mode) \
        if missing and went and new_envelope_refused is None else None
    quiet = [g for g in dict.fromkeys(lookup_only) if g and g not in guardians]
    held = {}   # a guardian here whose account can't sign: their refusal stands if DocuSign has no copy of theirs
    for gid in missing:
        plan = ([countersigner] if countersigner else []) + [{"role": "guardian", "user_id": gid}]
        try:
            rows.append((gid, await envelopes.load_signers(db, plan, barn_id=parent["barn_id"])))
        except envelopes.SendRefused as refusal:   # one guardian's account never holds back the others
            earlier = await db[collection].find_one(
                {"id": child_id(parent["id"], gid), "barn_id": parent["barn_id"], "provider_envelope_id": None},
                {"_id": 0, f"{envelopes.SEND_FIELD}.uncertain": 1})
            if ((earlier or {}).get(envelopes.SEND_FIELD) or {}).get("uncertain"):
                quiet.append(gid)   # this account can't sign now, but its copy may have gone: looked up only
                held[gid] = refusal
                continue
            refused[gid] = refusal.code
            errors[gid] = refusal
    # Looked up only: the copy's own earlier attempt is all that is asked of DocuSign (docusign_envelopes.send, with a
    # refusal of its own, which none there raises back once the attempt is settled), so nothing is posted.
    looked_up, not_again = [], envelopes.SendRefused(409, "copy_looked_up_only",
                                                     "This guardian's copy is only looked up, never sent again.")
    # A withheld guardian's copy found still open is voided at DocuSign: no signature on it can be consent now (the
    # lead's ruling on #2117). When who is withheld can't be read, none is voided: a signature then doesn't count
    # until it can be read either (settle).
    withheld: Optional[set] = set()
    if quiet:
        from core import safeguarding
        try:
            withheld = {str(g) for g in await safeguarding.guardian_notice_exceptions(
                db, parent.get("subject_student_profile_id")) if g}
        except PyMongoError as error:
            # Each copy found open is marked instead, and voided by a later settle (the sweep) once the reports can be
            # read and show its guardian withheld (the independent review of 5dcc52bf..67f07952, finding 3).
            log.warning("guardian copies of request %s: who is withheld wasn't read (%s), so a copy found open is "
                        "checked again later", parent.get("id"), type(error).__name__)
            withheld = None
    for gid in quiet:
        child = await db[collection].find_one({"id": child_id(parent["id"], gid), "barn_id": parent["barn_id"],
                                               "provider_envelope_id": None}, {"_id": 0})
        if not ((child or {}).get(envelopes.SEND_FIELD) or {}).get("uncertain"):
            continue
        # None there, a guardian here whose account can't sign is refused as without the lookup (CodeRabbit
        # 4986753190 on #2117): the answer is the same on this send and the next. With new copies refused, that refusal
        # is the answer, as for everyone else.
        own = held.get(gid) if new_envelope_refused is None else None
        try:
            await envelopes.send(db, collection=collection, doc=child, send_mode=send_mode, extra_update={}, env=env,
                                 new_envelope_refused=new_envelope_refused, refused=own or not_again)
        except envelopes.SendRefused as refusal:
            if refusal is not not_again:   # none there is settled; anything else (DocuSign not reached) is said
                refused[gid] = refusal.code
                errors[gid] = refusal
            continue
        sent.append(gid)
        new.append(gid)
        looked_up.append(gid)
        if withheld is None:
            await db[collection].update_one(
                {"id": child_id(parent["id"], gid), "barn_id": parent["barn_id"],
                 "local_status": {"$nin": sorted(TERMINAL)}},
                {"$set": {WITHHELD_CHECK: {"state": "unread", "at": _now(), "found_at": _now()}}})
        elif str(gid) in withheld:
            await _void_withheld_copy(db, collection, child_id(parent["id"], gid), parent["barn_id"], env)
    if new_envelope_refused is None:
        # A copy to be posted whose earlier attempt may have reached DocuSign is looked up the same way first, before
        # any copy is posted (the independent review of #2117, item 1): found, it went, on its own attempt's text, and
        # is checked below with the rest; none there, its attempt is settled and it is posted as any other. A lookup
        # that fails is the copy's refusal, as it was when the copy's own send looked it up (another send recording it
        # meanwhile is left to the loop below, which counts it as sent).
        for gid, signers in list(rows):
            child = await db[collection].find_one({"id": child_id(parent["id"], gid), "barn_id": parent["barn_id"],
                                                   "provider_envelope_id": None}, {"_id": 0})
            if not ((child or {}).get(envelopes.SEND_FIELD) or {}).get("uncertain"):
                continue
            try:
                await envelopes.send(db, collection=collection, doc=child, send_mode=send_mode, extra_update={},
                                     env=env, refused=not_again)
            except envelopes.SendRefused as refusal:
                if refusal is not not_again and refusal.code != "already_sent":
                    rows.remove((gid, signers))
                    refused[gid] = refusal.code
                    errors[gid] = refusal
                continue
            rows.remove((gid, signers))
            sent.append(gid)
            new.append(gid)
            looked_up.append(gid)
    # A copy recorded just now went too: the rest keep to its mode and text, checked again before any is posted
    # (CodeRabbit 4986753193 on #2117). They disagree, and no new copy goes: each is only looked up, as with new copies
    # refused. Raising instead would leave the request unwritten and a copy found ended never settled.
    conflict = early
    if looked_up:
        went, went_modes, agreement_mode = await copies_that_went()
        if conflict is None and rows and new_envelope_refused is None:
            conflict = disagreement(went, went_modes, agreement_mode)
    if conflict is not None:
        for gid, signers in list(rows):
            earlier = await db[collection].find_one({"id": child_id(parent["id"], gid), "barn_id": parent["barn_id"]},
                                                    {"_id": 0, f"{envelopes.SEND_FIELD}.uncertain": 1})
            if not ((earlier or {}).get(envelopes.SEND_FIELD) or {}).get("uncertain"):
                rows.remove((gid, signers))
                refused[gid] = conflict.code
                errors[gid] = conflict
    # A send that stalled past its claim may find its request voided since (an amendment's draft, as not sent:
    # CodeRabbit's review 6403331752 on #2095, its finding on parent-level cancellation). Before each copy, and again by
    # docusign_envelopes.send once the copy's attempt is written and before anything is posted, the request is read:
    # voided, or a void under way, and no copy goes (Stopped). A void takes its claim before it reads the copies, so
    # it sees that attempt, or the send sees the void.

    # Stopped once a copy went (the lead on #2117, 7882430142, change 3), the send doesn't stop there: what went is
    # recorded on the request (never one voided), its guardians told and the send audited, and every copy left is
    # answered as not sent, for that reason. Stopped before any went, nothing is written, as before.
    stopped: Optional[envelopes.SendRefused] = None

    async def still_open() -> None:
        await _open_for_copies(db, collection, parent)
    for gid, signers in rows:
        if stopped is None:
            try:
                await still_open()
            except Stopped as stop:
                if not new:
                    raise
                stopped = stop
        if stopped is not None:
            refused[gid] = stopped.code
            errors[gid] = stopped
            continue
        row = child_row(parent, gid, [s["user_id"] for s in signers])
        await _renew_withheld_voided(db, collection, row)
        await db[collection].update_one({"id": row["id"], "barn_id": row["barn_id"]}, {"$setOnInsert": row}, upsert=True)
        child = await db[collection].find_one({"id": row["id"], "barn_id": row["barn_id"]}, {"_id": 0})
        if child.get("provider_envelope_id"):   # another send of this request sent it meanwhile
            sent.append(gid)
            raced.append(gid)
            continue
        try:
            # With no text to send (a send refused before any copy goes, while a copy's earlier attempt may have
            # reached DocuSign), a copy is only looked up: found, it is recorded; none there, its attempt is settled
            # and the refusal stands (docusign_envelopes.send, ``refused``; CodeRabbit on #2095).
            await envelopes.send(
                db, collection=collection, doc=child, title=title, text_row=text_row, signers=signers,
                send_mode=send_mode, extra_update={}, env=env, new_envelope_refused=new_envelope_refused,
                refused=conflict or (new_envelope_refused if text_row is None else None), fence=still_open,
                horse_name=horse_name)
            sent.append(gid)
            new.append(gid)
        except Stopped as stop:
            if not new:
                raise
            stopped = stop
            refused[gid] = stop.code
            errors[gid] = stop
        except envelopes.SendRefused as refusal:
            refused[gid] = refusal.code
            errors[gid] = refusal
    if early is not None and not new and not raced:
        raise early   # every unconfirmed copy was looked up and none was there: refused, as before the lookups
    now = _now()
    # A retry that sent none of the missing copies (and found none sent meanwhile) changes nothing on the request:
    # the route refuses it, so it must not refresh the guard's state token or anything else as a send would. Unless
    # the request's record is behind (an earlier send went but stopped before recording it): then it is caught up.
    recorded = {str(g) for g in (parent.get(FANOUT_FIELD) or {}).get("sent_user_ids") or []}
    behind = [g for g in sent if str(g) not in recorded]
    # With new copies refused (FF-30-R001 PR A), a retry that found and recorded nothing is the same: nothing changes.
    sent_nothing_new = bool(parent.get(FANOUT_FIELD) and (refused or new_envelope_refused is not None)
                            and not new and not raced and not behind)
    # The first send's mode is the agreement's: a later send never changes it (copies of one agreement stay test or
    # live), even one that found nothing missing.
    mode = agreement_mode or send_mode
    if sent and not sent_nothing_new:
        # Never to a request voided meanwhile (see still_open above).
        await db[collection].update_one(
            {"id": parent["id"], "barn_id": parent["barn_id"], CONSENT_FIELD: {"$exists": False},
             "local_status": {"$ne": "voided"}},
            {"$set": {f"{FANOUT_FIELD}.guardian_user_ids": list(dict.fromkeys(list(guardians) + looked_up)),
                      f"{FANOUT_FIELD}.mode": mode, f"{FANOUT_FIELD}.updated_at": now, "updated_at": now,
                      **extra_update},
             # Added to, never replaced: a concurrent send that saw a copy still being sent must not undo it.
             "$addToSet": {f"{FANOUT_FIELD}.sent_user_ids": {"$each": sent + went_ended}},
             # a new copy is out: no longer "no copy open" (STAFF_FLAG)
             **({"$pull": {STAFF_FLAG: "no_copy_open"}} if new else {})})
        # Sent, unless a guardian signed meanwhile: with signed copies on, a request reads completed before its
        # consent counts, and a send still going out must not set it back (CodeRabbit on #1690). Off, a request is
        # completed only with its consent, which the filter above already excludes.
        await db[collection].update_one(
            {"id": parent["id"], "barn_id": parent["barn_id"], CONSENT_FIELD: {"$exists": False},
             "local_status": {"$nin": ["completed", "voided"]}},
            {"$set": {"status": "sent", "local_status": "sent", "provider_status": "sent"}})
        # A copy found has the status DocuSign reports for it, which may already be signed or ended, and no webhook for
        # it will come again (it had no envelope id when one came). Its guardian isn't told it was sent to sign, and the
        # request is settled from it below. Every copy of the request that went and has ended is, not only one found by
        # this send: a send that stopped after recording one left it to the next, which counts it as sent (the
        # independent review of #2117, item 2). Settling again changes nothing, and tells nobody twice.
        found_ended = await db[collection].find({PARENT_FIELD: parent["id"], "barn_id": parent["barn_id"],
                                                 "provider_envelope_id": {"$ne": None},
                                                 "local_status": {"$in": sorted(TERMINAL)}}, {"_id": 0}).to_list(None)
        ended_ids = {str(found.get("guardian_user_id")) for found in found_ended}
        untold = ended_ids | set(quiet)   # a copy only looked up is never announced to its guardian as sent
        # A send refused before any copy went reads no title, so the request names itself, as its other notices do.
        heading = title or str(parent.get("display_name") or "An agreement")
        await _notify(db, user_ids=[g for g in sent if str(g) not in untold], parent=parent, event="guardian_copies_sent",
                      title=f"{heading}: sent to each guardian",
                      summary="Each of the child's guardians has been sent this agreement to sign. "
                              "The first signature completes it and the other copies are cancelled.")
        for found in found_ended:
            await settle(db, collection=collection, child=found, env=env)
        # A guardian may have signed while later copies were still being sent:
        # settle again so a copy sent after the first signature is voided.
        current = await db[collection].find_one({"id": parent["id"], "barn_id": parent["barn_id"]}, {"_id": 0, CONSENT_FIELD: 1})
        if (current or {}).get(CONSENT_FIELD):
            any_copy = await db[collection].find_one({PARENT_FIELD: parent["id"], "barn_id": parent["barn_id"]}, {"_id": 0})
            await settle(db, collection=collection, child=any_copy, env=env)
        sent = sent + went_ended
    return {"sent": sent, "new": new, "raced": raced, "sent_nothing_new": sent_nothing_new, "mode": mode,
            "refused": refused, "errors": errors}


def _completion_key(row: Dict[str, Any]) -> str:
    """Completion time as one UTC format (so strings compare as instants),
    then the envelope id to break a tie. An unreadable time sorts last."""
    raw = str(row.get("provider_event_at") or row.get("provider_status_changed_at")
              or row.get("updated_at") or "").strip()
    try:
        when = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        when = when if when.tzinfo else when.replace(tzinfo=timezone.utc)
        stamp = when.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
    except ValueError:
        stamp = "9999-12-31T23:59:59.999999Z"
    return f"{stamp}|{row.get('provider_envelope_id') or ''}"


_tasks: set = set()


def _spawn(coro) -> None:
    """Run DocuSign calls after the webhook has answered (a held reference
    keeps the task alive)."""
    import asyncio
    task = asyncio.get_running_loop().create_task(coro)
    _tasks.add(task)
    task.add_done_callback(_tasks.discard)


async def drain() -> None:
    """Wait for background voids (tests, shutdown)."""
    import asyncio
    while _tasks:
        await asyncio.gather(*list(_tasks), return_exceptions=True)


async def verified_guardians(db, *, doc: Dict[str, Any], student: Dict[str, Any], action: str,
                            expected_state_token: Optional[str] = None) -> Dict[str, Any]:
    """Every verified guardian of the request's student (founder, 28 Oct): the student's active guardian links, plus
    anyone the request names, never the minor, each checked by the guardian guard on its own. Send uses it for whom
    each copy goes to (routes/docusign_sending), and an amendment for who decides (core/agreement_amendments), so the
    two never drift. Returns ``verified`` (in order), ``candidates``, the ``workflow`` and the ``last_gate``.

    A guardian withheld from notices about this student by a protected report (HLF-115, C48:
    safeguarding.guardian_notice_exceptions) is neither a candidate nor verified: never told, never deciding, sent no
    copy, as every message path leaves them out (the lead's review of #2095, 7823962284). They aren't gated either, so
    with only withheld guardians left a refusal reads as when nobody passes the guard. A read of those reports that
    fails raises (PyMongoError), so send and propose refuse, and reads treat it as nobody deciding."""
    from core.minor_safety import DECISION_ALLOW, guardian_minor_workflow_gate, load_guardian_minor_authority_rows
    from core.safeguarding import guardian_notice_exceptions
    from routes.document_signatures import _document_guard_workflow, _student_account_ids
    workflow = doc.get("guardian_guard_workflow") or _document_guard_workflow(doc.get("document_type"))
    links, consents = await load_guardian_minor_authority_rows(
        db, barn_id=doc["barn_id"], student_profile_ids=[student.get("id")], workflow=workflow)
    linked = [str(link.get("guardian_user_id")) for link in links
              if link.get("status") == "active" and link.get("guardian_user_id")]
    named = [str(u) for u in doc.get("required_signer_user_ids") or []]
    # Every account field of the profile is the student's, as request create reads it (CodeRabbit's review 6403331752
    # on #2095, its additional comment on this line): a guardian link to one of them never makes the student a guardian.
    minor_ids = _student_account_ids(student) | {str(doc.get("subject_user_id") or "")}
    everyone = [g for g in dict.fromkeys(linked + named) if g and g not in minor_ids]
    withheld = {str(g) for g in await guardian_notice_exceptions(db, student.get("id")) if g}
    candidates = [g for g in everyone if g not in withheld]
    verified, last_gate = [], None

    def guard(participants: List[str]) -> Dict[str, Any]:
        return guardian_minor_workflow_gate(
            workflow=workflow, students=[student], guardian_links=links, workflow_consents=consents,
            barn_id=doc["barn_id"], participant_user_ids=participants,
            scope_reference=doc.get("guardian_guard_scope_reference") or f"document_request:{doc['id']}",
            policy_version=doc.get("guardian_guard_policy_version") or f"{doc.get('document_type')}-v1",
            expected_state_token=expected_state_token, require_guardian_participant=True, action=action)

    for gid in everyone:
        if gid in withheld:
            continue
        gate = guard([gid])
        last_gate = gate
        # The guard must name this person as a qualifying guardian: an "allow" with nobody qualifying (a student now
        # an adult) is not one.
        qualifying = [str(q) for q in gate.get("qualifying_guardian_user_ids") or []]
        if gate["decision"] == DECISION_ALLOW and gid in qualifying:
            verified.append(gid)
    if last_gate is None and everyone:
        # Only withheld guardians: the guard answers as for nobody, so a refusal reads as when none passes it.
        last_gate = guard([])
    return {"verified": verified, "candidates": candidates, "workflow": workflow, "last_gate": last_gate}


async def _still_verified(db, parent: Dict[str, Any], guardian_user_id: Optional[str]) -> bool:
    """The same guardian guard as at send, for the guardian whose copy
    completed: a current, qualifying guardian of the student now."""
    from core.minor_safety import DECISION_ALLOW, guardian_minor_workflow_gate, load_guardian_minor_authority_rows
    student_id = parent.get("subject_student_profile_id")
    if not student_id or not guardian_user_id:
        return False
    student = await db.student_profiles.find_one({"id": student_id, "barn_id": parent.get("barn_id")}, {"_id": 0})
    if not student:
        return False
    # An account the profile names as the student's is never their guardian, as at send (verified_guardians), whoever
    # its copy went to before the profile named it (CodeRabbit's architecture finding 1 on #2117).
    from routes.document_signatures import _student_account_ids
    if str(guardian_user_id) in _student_account_ids(student) | {str(parent.get("subject_user_id") or "")}:
        return False
    workflow = parent.get("guardian_guard_workflow") or "document_signature"
    links, consents = await load_guardian_minor_authority_rows(db, barn_id=parent["barn_id"], student_profile_ids=[student_id],
                                                               workflow=workflow)
    gate = guardian_minor_workflow_gate(
        workflow=workflow, students=[student], guardian_links=links, workflow_consents=consents, barn_id=parent["barn_id"],
        participant_user_ids=[guardian_user_id],
        scope_reference=parent.get("guardian_guard_scope_reference") or f"document_request:{parent['id']}",
        policy_version=parent.get("guardian_guard_policy_version") or f"{parent.get('document_type')}-v1",
        require_guardian_participant=True, action="document_request.guardian_copy_completed")
    return gate["decision"] == DECISION_ALLOW and guardian_user_id in [str(q) for q in gate.get("qualifying_guardian_user_ids") or []]


async def still_verified(db, parent: Dict[str, Any], guardian_user_id: Optional[str]) -> bool:
    """The same guard, by a public name, for whoever must know at read time whether a guardian still qualifies
    (FF-30-R006 F1c: opening a minor's stored signed copy)."""
    return await _still_verified(db, parent, guardian_user_id)


async def _void(db, collection: str, row: Dict[str, Any], env: Mapping[str, str], *, neutral: bool = False) -> None:
    """Void one open copy: one voider at a time (a claim, reclaimed after five
    minutes), retried briefly, then by the sweep with a back-off, and handed
    to staff after VOID_MAX_ATTEMPTS."""
    import asyncio
    from datetime import timedelta
    now = datetime.now(timezone.utc)
    stale = (now - timedelta(seconds=VOID_STALE_AFTER_SECONDS)).isoformat()
    from pymongo import ReturnDocument
    claimed = await db[collection].find_one_and_update(
        {"id": row["id"], "barn_id": row["barn_id"],
         "$or": [{f"{VOID_FIELD}.state": {"$in": [None, "pending"]}},
                 # a failed void is retried no sooner than the back-off, however many events arrive
                 {f"{VOID_FIELD}.state": "void_failed",
                  f"{VOID_FIELD}.at": {"$lt": (now - timedelta(seconds=VOID_BACKOFF_SECONDS)).isoformat()}},
                 {f"{VOID_FIELD}.state": "voiding", f"{VOID_FIELD}.at": {"$lt": stale}}]},
        {"$set": {f"{VOID_FIELD}.state": "voiding", f"{VOID_FIELD}.at": now.isoformat()},
         "$inc": {f"{VOID_FIELD}.attempts": 1}},
        projection={"_id": 0, VOID_FIELD: 1}, return_document=ReturnDocument.AFTER)
    if claimed is None:
        return  # another settle is voiding it, or it is done
    # The reason DocuSign shows the recipient is chosen now, as the void runs, never from the caller's earlier read of
    # the copy: a copy marked for a withheld guardian's void since (the independent review of round 5, finding 3), or
    # one whose holder is withheld now, as a stale claim reclaimed after they were withheld (the independent review of
    # round 6, finding 6), is voided neutrally. So is every copy while who is withheld can't be read.
    if not neutral and (claimed.get(VOID_FIELD) or {}).get("why") != WITHHELD_VOID:
        held = await _holder_withheld(db, row)
        if held:
            await db[collection].update_one({"id": row["id"], "barn_id": row["barn_id"]},
                                            {"$set": {f"{VOID_FIELD}.why": WITHHELD_VOID}})
        neutral = held is not False
    else:
        neutral = True
    outcome = "void_failed"
    for delay in (0.0, *VOID_RETRY_DELAYS):
        if delay:
            await asyncio.sleep(delay)
        try:
            outcome = await asyncio.to_thread(
                envelopes.void_envelope, env, row["provider_envelope_id"],
                reason=WITHHELD_VOID_REASON if neutral else "Another guardian signed this agreement.")
            break
        except Exception:  # noqa: BLE001 - retried below, then by the sweep
            log.warning("voiding guardian envelope for %s failed", row["id"])
    current = await db[collection].find_one({"id": row["id"], "barn_id": row["barn_id"]}, {"_id": 0, VOID_FIELD: 1})
    if outcome == "void_failed" and int(((current or {}).get(VOID_FIELD) or {}).get("attempts") or 0) >= VOID_MAX_ATTEMPTS:
        outcome = "abandoned"
        # Staff are asked to void it in DocuSign. Once a copy counted, the request is ended there (void_abandoned), as
        # before. A withheld guardian's copy is voided before any counts: its void only flags the request, so the copies
        # still to go to verified guardians go, and it never reads as ended (the independent review of
        # 5dcc52bf..67f07952, finding 4).
        # One write, so a consent landing meanwhile never leaves it unflagged (the independent review of round 5,
        # finding 6): staff are always told, and void_abandoned is added only beside a consent.
        await db[collection].update_one({"id": row.get(PARENT_FIELD), "barn_id": row["barn_id"]}, [{"$set": {
            STAFF_FLAG: {"$setUnion": [{"$ifNull": [f"${STAFF_FLAG}", []]}, ["void_abandoned"]]},
            "guardian_attention": {"$cond": [{"$eq": [{"$type": f"${CONSENT_FIELD}"}, "missing"]},
                                             "$guardian_attention", "void_abandoned"]}}}])
    await db[collection].update_one({"id": row["id"], "barn_id": row["barn_id"]},
                                    {"$set": {f"{VOID_FIELD}.state": outcome, f"{VOID_FIELD}.at": _now()}})


async def _holder_withheld(db, row: Dict[str, Any]) -> Optional[bool]:
    """Whether this copy's guardian is withheld now from notices about its student (safeguarding.
    guardian_notice_exceptions); None when that can't be read."""
    from core import safeguarding
    try:
        withheld = {str(g) for g in await safeguarding.guardian_notice_exceptions(
            db, row.get("subject_student_profile_id")) if g}
    except PyMongoError as error:
        log.warning("guardian copy %s: who is withheld wasn't read (%s), so it is voided with the neutral reason",
                    row.get("id"), type(error).__name__)
        return None
    return str(row.get("guardian_user_id") or "") in withheld


async def _void_withheld_copy(db, collection: str, copy_id: str, barn_id: str,
                              env: Optional[Mapping[str, str]]) -> None:
    """A withheld guardian's copy a retry found still open is voided at DocuSign, as settle voids an open copy: no
    signature on it can be consent now (the lead's ruling on #2117). Marked first, so the sweep finishes a void that
    doesn't (settle voids such a copy whether or not another counts)."""
    await _mark_withheld_void(db, collection, copy_id, barn_id)
    row = await db[collection].find_one({"id": copy_id, "barn_id": barn_id}, {"_id": 0})
    if row and row.get("local_status") not in TERMINAL and (row.get(VOID_FIELD) or {}).get("why") == WITHHELD_VOID:
        await _void(db, collection, row, env if env is not None else os.environ)


async def _mark_withheld_void(db, collection: str, copy_id: str, barn_id: str) -> None:
    """Durable before any DocuSign call: this open copy of a withheld guardian owes a void (settle, the sweep), with the
    neutral reason, also when it already owed one (another guardian's copy counted) not yet under way."""
    scope = {"id": copy_id, "barn_id": barn_id, "provider_envelope_id": {"$ne": None},
             "local_status": {"$nin": sorted(TERMINAL)}}
    await db[collection].update_one(
        {**scope, f"{VOID_FIELD}.state": {"$exists": False}},
        {"$set": {f"{VOID_FIELD}.state": "pending", f"{VOID_FIELD}.at": _now(), f"{VOID_FIELD}.why": WITHHELD_VOID}})
    await db[collection].update_one({**scope, f"{VOID_FIELD}.state": {"$in": ["pending", "void_failed"]}},
                                    {"$set": {f"{VOID_FIELD}.why": WITHHELD_VOID}})


def _instant(value: Any) -> Optional[datetime]:
    try:
        parsed = datetime.fromisoformat(str(value).strip().replace("Z", "+00:00")) if value else None
    except ValueError:
        return None
    return parsed if parsed and parsed.tzinfo else None


def _docusign_completed_at(row: Dict[str, Any]) -> Optional[datetime]:
    """When DocuSign says this copy completed, as a cover's signing day reads it (agreement_amendments._completion_day):
    the applied completion's own status time, or, with no webhook observation, the status time stored with it (a
    completion write, or a lookup's). None when DocuSign gave none: when it was heard isn't when it was signed."""
    applied = row.get("webhook_last_applied")
    if isinstance(applied, dict):
        return _instant(applied.get("changed_at")) if applied.get("status") == "completed" else None
    return _instant(row.get("provider_status_changed_at")) if row.get("local_status") == "completed" else None


async def _withholding_periods(db, parent: Dict[str, Any]) -> Optional[Dict[str, List[Dict[str, Any]]]]:
    """{guardian: every period a report withheld them, ended or not} for the request's student
    (safeguarding.guardian_notice_exception_periods); None when the reports can't be read."""
    from core import safeguarding
    try:
        periods = await safeguarding.guardian_notice_exception_periods(db, parent.get("subject_student_profile_id"))
    except PyMongoError as error:
        log.warning("guardian copies of request %s: who is withheld wasn't read (%s), so no signature counts yet; "
                    "each is checked again once it can be", parent.get("id"), type(error).__name__)
        return None
    return {str(g): p for g, p in periods.items() if g}


def _outside_withholding(when: Optional[datetime], periods: List[Dict[str, Any]],
                         copy_made: Optional[datetime] = None) -> bool:
    """Whether a signature made at ``when`` (DocuSign's time) falls in none of these periods: before a period's start,
    or at or after its end, each known. A time not known, either side, fails closed. A period known to have ended by
    the time the copy was made (``copy_made``, before it was posted) can't hold its signature, and is left out (the
    independent review of round 5 on #2117, finding 4)."""
    for period in periods:
        start, end = _instant(period.get("start")), _instant(period.get("end")) if period.get("ended") else None
        if end and copy_made and end <= copy_made:
            continue
        if when is None or not ((start and when < start) or (end and when >= end)):
            return False
    return True


def _withheld_since(when: Optional[datetime], periods: List[Dict[str, Any]],
                    copy_made: Optional[datetime] = None) -> bool:
    """Whether these periods withheld their guardian at ``when`` or at any time since: a period not known to have
    ended by then. With ``when`` not known, any period does, so it fails closed; one known to have ended by the time
    the copy was made never does (as in _outside_withholding)."""
    for period in periods:
        end = _instant(period.get("end")) if period.get("ended") else None
        if end and copy_made and end <= copy_made:
            continue
        if when is None or end is None or end > when:
            return True
    return False


def _withheld_at(when: Optional[datetime], periods: List[Dict[str, Any]]) -> bool:
    """Whether one of these periods is known to have withheld its guardian at ``when``: begun by then, and not ended by
    then. A time not known, either side, isn't known to (so nothing is voided on it)."""
    for period in periods:
        start, end = _instant(period.get("start")), _instant(period.get("end")) if period.get("ended") else None
        if when and start and start <= when and (not period.get("ended") or (end and end > when)):
            return True
    return False


def _signing_time(counted: Optional[Dict[str, Any]], consent: Dict[str, Any]) -> Optional[datetime]:
    """The earliest known time of the counted signature: DocuSign's completion, else when its consent was recorded."""
    known = [t for t in (_docusign_completed_at(counted) if counted else None, _instant(consent.get("completed_at")),
                         _instant(consent.get("recorded_at"))) if t]
    return min(known) if known else None


async def _void_open(db, collection: str, rows: List[Dict[str, Any]], winner: str, env: Mapping[str, str], *,
                     neutral: bool = False) -> None:
    for row in rows:
        if row["id"] != winner and row.get("local_status") not in TERMINAL and row.get("provider_envelope_id"):
            await _void(db, collection, row, env, neutral=neutral)


async def settle(db, *, collection: str, child: Dict[str, Any], env: Optional[Mapping[str, str]] = None,
                 background: bool = False) -> Optional[Dict[str, Any]]:
    """After a status change on a guardian's envelope: choose the consent,
    mark the rest, void what is still open (after the caller returns when
    ``background``). Safe to run concurrently and repeatedly. Returns the
    request's consent, if any."""
    from core import agreement_text_receipts as receipts
    parent_id = (child or {}).get(PARENT_FIELD)
    if not parent_id:
        return None
    barn_id = child.get("barn_id")
    parent = await db[collection].find_one({"id": parent_id, "barn_id": barn_id}, {"_id": 0}) or {}
    rows = await db[collection].find({PARENT_FIELD: parent_id, "barn_id": barn_id}, {"_id": 0}).to_list(50)
    completed_rows = [r for r in rows if r.get("local_status") == "completed"]
    not_counted = {r["id"] for r in completed_rows if not await _still_verified(db, parent, r.get("guardian_user_id"))}
    # The lead's ruling on #2117 (7882430142): a signature made while its guardian is withheld (HLF-115, C48) isn't
    # consent; one made before the withholding began still is (the owner, 7862882335). Judged at signing, against every
    # period a report withheld them, whatever the reports say now (the independent review of 5dcc52bf..67f07952,
    # finding 1): it counts only when DocuSign's completion time is known and falls in none of them. While the reports
    # can't be read, no signature counts and nothing is concluded: the copy is marked, and the sweep settles it again.
    # (Every completed copy is judged so below, also one that fails the guardian check for another reason.)
    # A copy a retry found open while who is withheld couldn't be read (fan_out) is voided once they can be read and
    # show its guardian withheld now (the independent review of 5dcc52bf..67f07952, finding 3); until then it waits.
    found_open = [r for r in rows if (r.get(WITHHELD_CHECK) or {}).get("state") == "unread"
                  and r.get("local_status") not in TERMINAL]
    # A withheld guardian's copy still open is voided only at an event that has nothing to do with the report
    # withholding them (the owner's decision on #2117, Q4: "only on unrelated events"): another guardian's consent
    # counting, a send finding the copy open (the lead's change 1; here, one found while the reports couldn't be read),
    # or staff. Never by a settle or the sweep just because its guardian is withheld now: DocuSign emails the void, and
    # the request would change with it, at about the time the report was made (the independent review of round 6,
    # finding 1). Until then the copy stays open, and a signature on it never counts.
    periods = await _withholding_periods(db, parent) if completed_rows or found_open else {}
    # While the reports can't be read no signature counts, and nobody is told one doesn't: each is checked again once
    # they can be (the independent review of round 6, finding 4).
    unread = {r["id"] for r in completed_rows + found_open} if periods is None else set()
    # Whether a guardian is told is judged by when they signed, never by now (the independent review of round 6,
    # findings 4 and 5): withheld then, or at any time since, they never are, as a notice now would date the report
    # (whatever their standing, and whatever else keeps the signature from counting). Staff decide, as for any
    # signature that doesn't count. A signature made in a withholding period never counts (round 5, finding 1).
    held_since_signing = set()
    for r in completed_rows if periods else ():
        gid = str(r.get("guardian_user_id") or "")
        if gid not in periods:
            continue
        when, made = _docusign_completed_at(r), _instant(r.get("created_at"))
        if _withheld_since(when, periods[gid], made):
            held_since_signing.add(r["id"])
        if not _outside_withholding(when, periods[gid], made):
            not_counted.add(r["id"])   # signed while withheld, or not known to have been outside every withholding
    # Judged by when it was found, never by now (the independent review of round 7, finding 3): a report made after the
    # send that found it never voids it, or the void would follow the report.
    withheld_open = [r for r in found_open if _withheld_at(
        _instant((r.get(WITHHELD_CHECK) or {}).get("found_at") or (r.get(WITHHELD_CHECK) or {}).get("at")),
        (periods or {}).get(str(r.get("guardian_user_id") or "")) or [])]
    for r in withheld_open:
        await _mark_withheld_void(db, collection, r["id"], barn_id)
    # FF-30-R006 F1b (lead FQ-1): with the signed-copies switch on, a copy counts only once its own signed copy is
    # verified. One that cannot be verified never counts, and it isn't its guardian's doing, so they aren't told.
    from core import docusign_signed_copies as copies
    gated = copies.enabled(env)
    unverifiable = {r["id"] for r in rows if gated and r.get("local_status") == "completed" and r["id"] not in not_counted
                    and (r.get(copies.FIELD) or {}).get("state") in (copies.FAILED, copies.MISMATCH)}
    completed = sorted((r for r in rows if r.get("local_status") == "completed" and r["id"] not in not_counted
                        and r["id"] not in unverifiable and r["id"] not in unread), key=_completion_key)
    awaiting = bool(gated and completed)
    if gated:
        # The first in completion order counts once verified; while it is still being checked none counts yet, so
        # the consent never moves to a later copy and back.
        completed = completed[:1] if completed and (completed[0].get(copies.FIELD) or {}).get("state") == copies.VERIFIED \
            else []
        awaiting = awaiting and not completed
        if (awaiting or unverifiable) and parent.get("local_status") != "completed":
            # Lead FQ-1 (22 Nov 2026): "the status still reads completed at once". A guardian signed; only the consent
            # (and the lease it starts) waits for a verified copy. Never over a request voided here: staff ended it
            # (an amendment draft whose copies all ended with none counted), and a later event for a copy doesn't
            # bring it back (CodeRabbit 4986753182 on #2117). No parent write below does either.
            await db[collection].update_one(
                {"id": parent_id, "barn_id": barn_id, "local_status": {"$nin": ["completed", "voided"]}},
                {"$set": {"status": "completed", "local_status": "completed", "provider_status": "completed",
                          # As an adult's completed request reads until its copy is verified, so paperwork review
                          # shows the uncertainty (review at 60bcb20d); the counted consent replaces it.
                          "provider_completion_evidence": "callback_only", "updated_at": _now()}})
    if completed:
        first = completed[0]
        key = _completion_key(first)
        consent = {"guardian_user_id": first.get("guardian_user_id"), "row_id": first["id"],
                   "completed_at": first.get("provider_event_at") or first.get("provider_status_changed_at"), "order_key": key, "recorded_at": _now()}
        update = {CONSENT_FIELD: consent, "status": "completed", "local_status": "completed", "provider_status": "completed",
                  "provider_completion_evidence": copies.EVIDENCE if gated else "callback_only",
                  "updated_at": consent["recorded_at"]}
        if first.get(receipts.ENVELOPE_FIELD):
            update[receipts.ENVELOPE_FIELD] = first[receipts.ENVELOPE_FIELD]
        # Only ever towards an earlier completion: concurrent settles agree.
        await db[collection].update_one(
            {"id": parent_id, "barn_id": barn_id, "local_status": {"$ne": "voided"},
             "$or": [{CONSENT_FIELD: {"$exists": False}}, {f"{CONSENT_FIELD}.order_key": {"$gt": key}}]},
            {"$set": update})
        parent = await db[collection].find_one({"id": parent_id, "barn_id": barn_id}, {"_id": 0}) or {}
    winner = (parent.get(CONSENT_FIELD) or {}).get("row_id")
    if winner and set(parent.get(STAFF_FLAG) or []) & {"signature_not_counted", "no_copy_open"}:
        # A consent that counts settles what staff were asked to decide (the independent review of round 7, finding 4).
        await db[collection].update_one({"id": parent_id, "barn_id": barn_id, f"{CONSENT_FIELD}.row_id": winner},
                                        {"$pull": {STAFF_FLAG: {"$in": ["signature_not_counted", "no_copy_open"]}}})
    counted = next((r for r in rows if r["id"] == winner), None)
    if gated and counted and (counted.get(copies.FIELD) or {}).get("state") == copies.VERIFIED \
            and parent.get("provider_completion_evidence") != copies.EVIDENCE:
        # The counted copy is verified, whenever it counted (before the switch went on, or while an earlier copy is
        # still being checked): the consent stays as it is and now rests on a verified copy (CodeRabbit on #1690).
        await db[collection].update_one(
            {"id": parent_id, "barn_id": barn_id, f"{CONSENT_FIELD}.row_id": winner,
             "provider_completion_evidence": {"$ne": copies.EVIDENCE}},
            {"$set": {"provider_completion_evidence": copies.EVIDENCE}})
    for row in rows:
        role = COUNTED if row["id"] == winner else NOT_COUNTED if row["id"] in not_counted | unverifiable else \
            OPEN if row["id"] in unread else \
            (SUPERSEDED if winner or not gated else OPEN) if row.get("local_status") == "completed" else \
            VOIDED if row.get("local_status") in TERMINAL else OPEN
        fields = {ROLE_FIELD: role} if row.get(ROLE_FIELD) != role else {}
        if row.get("local_status") in TERMINAL and (row.get(VOID_FIELD) or {}).get("state") not in (None, *FINAL_VOID_STATES):
            fields[f"{VOID_FIELD}.state"] = "not_needed"   # it ended on its own: nothing left to void
        if row["id"] in unread:
            fields[f"{WITHHELD_CHECK}.state"] = "unread"   # checked again by the sweep (when it was found is kept)
            fields[f"{WITHHELD_CHECK}.at"] = _now()
        write = {"$set": fields} if fields else {}
        if row.get(WITHHELD_CHECK) and row["id"] not in unread:
            write["$unset"] = {WITHHELD_CHECK: ""}
        if write:
            await db[collection].update_one({"id": row["id"], "barn_id": barn_id}, write)
    if "void_abandoned" in (parent.get(STAFF_FLAG) or []) and not await db[collection].count_documents(
            {PARENT_FIELD: parent_id, "barn_id": barn_id, f"{VOID_FIELD}.state": "abandoned",
             "local_status": {"$nin": sorted(TERMINAL)}}):
        # Every copy whose void DocuSign never did has ended since (staff voided it there): nothing left to void. Both
        # of the abandoned void's messages go in one write, as the void wrote them (the lead on #2117 at ecd49964,
        # point 2: guardian_attention stayed, and paperwork review reads both).
        await db[collection].update_one({"id": parent_id, "barn_id": barn_id}, [{"$set": {
            STAFF_FLAG: {"$setDifference": [{"$ifNull": [f"${STAFF_FLAG}", []]}, ["void_abandoned"]]},
            "guardian_attention": {"$cond": [{"$eq": ["$guardian_attention", "void_abandoned"]}, "$$REMOVE",
                                             "$guardian_attention"]}}}])
    if not_counted and not winner:
        # Staff are told as soon as a signature can't count, while the other copies may still be signed: staff-only,
        # and it doesn't end the request (the independent review of round 6, finding 3).
        # Only while no consent is recorded, as the writes below (the lead on #2117 at ecd49964, point 4): a consent
        # landing after this settle read the request has decided it.
        await db[collection].update_one({"id": parent_id, "barn_id": barn_id, CONSENT_FIELD: {"$exists": False}},
                                        {"$addToSet": {STAFF_FLAG: "signature_not_counted"}})
    told = not_counted - held_since_signing - unread - {(parent.get(CONSENT_FIELD) or {}).get("row_id")}
    if told:
        await _notify(db, user_ids=[r.get("guardian_user_id") for r in rows if r["id"] in told], parent=parent,
                      event="guardian_signature_not_counted",
                      title=f"{parent.get('display_name') or 'An agreement'}: signature not counted",
                      summary="You signed this agreement, but you are not currently a verified guardian for the child, "
                              "so the barn cannot count your signature. The barn has been told.")
    if not winner:
        # A withheld guardian's open copy is voided whether or not another counts (marked above, or by fan_out).
        owed = {r["id"]: r for r in rows if (r.get(VOID_FIELD) or {}).get("why") == WITHHELD_VOID}
        owed.update({r["id"]: r for r in withheld_open})
        if owed:
            e = env if env is not None else os.environ
            if background:
                _spawn(_void_open(db, collection, list(owed.values()), "", e))
            else:
                await _void_open(db, collection, list(owed.values()), "", e)
        # A copy whose signed copy is still being checked may yet count: nothing is concluded while one is, nor while
        # a signature waits for the reports to be read. A withheld guardian's copy voided as such concludes nothing
        # (WITHHELD_VOIDED): with no other copy, the request stays open for the copies still to go.
        deciding = [r for r in rows if not _withheld_voided(r)]
        if deciding and all(r.get("local_status") in TERMINAL for r in deciding) and not awaiting and not unread:
            if not_counted:
                # A guardian signed, but not as a current verified guardian: staff decide (in paperwork review).
                update = {"guardian_attention": "signed_without_current_guardian_link", "updated_at": _now()}
            elif unverifiable:
                # Signed, but no signed copy could be verified: staff, never the guardian's own page (F1b).
                update = {"guardian_attention": "signed_copy_not_verified", "updated_at": _now()}
            else:
                statuses = {r.get("local_status") for r in deciding}
                outcome = "declined" if "declined" in statuses else "expired" if "expired" in statuses else "voided"
                update = {"status": outcome, "local_status": outcome, "updated_at": _now()}
            await db[collection].update_one({"id": parent_id, "barn_id": barn_id, CONSENT_FIELD: {"$exists": False},
                                             "local_status": {"$ne": "voided"}}, {"$set": update})
        elif not awaiting and not unread and any(_withheld_voided(r) for r in rows) and not copies_out(rows):
            # Her void left no copy out and none counted, and it ends nothing (the independent review of round 7,
            # finding 1): staff are flagged, with no reason given, at the void's own time (a send's, never the report's).
            # A send gives her a new copy once she is a verified guardian again, and a draft can be ended by staff.
            await db[collection].update_one({"id": parent_id, "barn_id": barn_id, CONSENT_FIELD: {"$exists": False}},
                                            {"$addToSet": {STAFF_FLAG: "no_copy_open"}})
        return None
    e = env if env is not None else os.environ
    # Durable before any DocuSign call: every open copy owes a void, so a
    # restart after this point leaves the sweep something to finish.
    for row in rows:
        if row["id"] != winner and row.get("local_status") not in TERMINAL and row.get("provider_envelope_id"):
            await db[collection].update_one(
                {"id": row["id"], "barn_id": barn_id, f"{VOID_FIELD}.state": {"$exists": False}},
                {"$set": {f"{VOID_FIELD}.state": "pending", f"{VOID_FIELD}.at": _now()}})
    # Who is withheld unread: every copy is voided with the neutral reason, as any may be a withheld guardian's.
    neutral = periods is None
    if background:
        _spawn(_void_open(db, collection, rows, winner, e, neutral=neutral))
    else:
        await _void_open(db, collection, rows, winner, e, neutral=neutral)
    title = str(parent.get("display_name") or "An agreement")
    # Judged by when the counted copy was signed, never by now (the independent review of round 6, finding 5): a
    # guardian withheld then, or at any time since, is never told, as a later settle (a void retried, a signed-copy
    # follow-up) would otherwise tell them once they stop being withheld. While the reports can't be read, nobody is.
    signing = _signing_time(counted, parent.get(CONSENT_FIELD) or {})
    others = [r for r in rows if r["id"] != winner and periods is not None and not _withheld_since(
        signing, periods.get(str(r.get("guardian_user_id") or "")) or [], _instant(r.get("created_at")))]
    await _notify(db, user_ids=[r.get("guardian_user_id") for r in others], parent=parent,
                  event="guardian_signed", title=f"{title}: signed by another guardian",
                  summary="Another of the child's guardians has signed this agreement, so it is complete. "
                          "You do not need to sign your copy; any copy still open is being cancelled.")
    if parent.get(receipts.ENVELOPE_FIELD):
        await receipts.record_receipt(db, collection, parent, local_status="completed", now=_now())
    return parent.get(CONSENT_FIELD)


async def sweep_pending_voids(db, *, collection: str, limit: int = 10, failed: Optional[List[str]] = None) -> int:
    """Settle requests with a copy whose void did not finish (DocuSign was
    unreachable, or the process stopped mid-void), or whose signature was
    checked while who is withheld couldn't be read (settle), oldest first,
    each no sooner than VOID_BACKOFF_SECONDS after its last try. Never a copy
    only because its guardian is withheld now (settle). A copy whose settle
    fails is logged by id, added to ``failed`` (the hourly job counts it as a
    failure of its run), and tried again on the next pass. Returns how many
    ran."""
    from datetime import timedelta
    now = datetime.now(timezone.utc)
    due = (now - timedelta(seconds=VOID_BACKOFF_SECONDS)).isoformat()
    stale = (now - timedelta(seconds=VOID_STALE_AFTER_SECONDS)).isoformat()
    rows = await db[collection].find(
        {PARENT_FIELD: {"$exists": True},
         "$or": [{f"{VOID_FIELD}.state": "pending"},
                 {f"{VOID_FIELD}.state": "void_failed", f"{VOID_FIELD}.at": {"$lt": due}},
                 {f"{VOID_FIELD}.state": "voiding", f"{VOID_FIELD}.at": {"$lt": stale}},
                 # a signature checked while who is withheld couldn't be read (settle): checked again
                 {f"{WITHHELD_CHECK}.state": "unread", f"{WITHHELD_CHECK}.at": {"$lt": due}}]},
        {"_id": 0}).sort(f"{VOID_FIELD}.at", 1).limit(limit).to_list(limit)
    for row in rows:
        # Each on its own: one copy whose settle fails never stops the rest, and is tried again on the next pass (the
        # independent review of round 5 on #2117, finding 7). Logged by id only.
        try:
            await settle(db, collection=collection, child=row)
        except Exception as error:  # noqa: BLE001
            log.warning("guardian copies' sweep: copy %s of request %s wasn't settled (%s); tried again on the next "
                        "pass", row.get("id"), row.get(PARENT_FIELD), type(error).__name__)
            if failed is not None:
                failed.append(str(row.get("id")))
    return len(rows)


async def settle_after_status(db, doc: Dict[str, Any]) -> None:
    """Called by the DocuSign webhook after it records a status (or finds no
    request for the envelope). The consent is recorded before this returns;
    DocuSign voids and the sweep run after the webhook has answered. Never
    raises: the status itself is already recorded."""
    from core.document_workflows import DOCUMENT_REQUESTS_COLLECTION
    try:
        if (doc or {}).get(PARENT_FIELD):
            child = await db[DOCUMENT_REQUESTS_COLLECTION].find_one({"id": doc["id"], "barn_id": doc.get("barn_id")}, {"_id": 0})
            if child:
                await settle(db, collection=DOCUMENT_REQUESTS_COLLECTION, child=child, background=True)
        _spawn(_sweep_quietly(db))
    except Exception:  # noqa: BLE001
        log.exception("settling guardian envelopes after a status for %s failed", (doc or {}).get("id"))


async def _sweep_quietly(db) -> None:
    from core.document_workflows import DOCUMENT_REQUESTS_COLLECTION
    try:
        await sweep_pending_voids(db, collection=DOCUMENT_REQUESTS_COLLECTION)
    except Exception:  # noqa: BLE001
        log.exception("sweeping guardian envelope voids failed")
