"""Sent-message corrections with visible lineage (FF-28-R011). Dormant:
the route answers 404 and the inbox carries no ``can_correct`` flag unless
``COMMS_FEATURES`` names ``message_corrections``.

Only the author corrects, only an ordinary composer message in the author's
current barn, and only the wording: recipients, subject, visibility, read
receipts and every linked record (request, invoice, care change, attendance)
stay as they were. The message keeps every version, original first, so a
reader can see what was first sent and when it changed. A correction never
approves or changes the linked record; the linked domain's own routes do.

Before the new wording is stored the send-time minor rules run again over
the stored recipients. A refusal blocks the correction, and when today's
rules would address the message differently (a new guardian to copy, a
withheld one) the correction is refused rather than re-addressing the
message: the author sends a new message instead. The same holds for any
guardian still on the message who is no longer a current guardian of a minor
it concerns (link revoked, account ended, or one the sender typed in), and
for a horse-care message whose recipients are no longer that horse's care
contacts. Each refusal fails closed.

An acknowledgment of an earlier wording stays on record but does not count
for the corrected one (core/provider_messaging.acknowledge_message). The
request ids that made each correction live in ``correction_requests``, a
private field ``message_response_projection`` never returns.

With ``IDENTITY_FEATURES=audit_context,correction_record_message`` on
(FF-43-R004 PR 3b), each correction also writes its common correction record
(core/corrections.py) in the same transaction as the new wording, and the
audit row names it. Either switch off: no record and no transaction.
"""
from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from fastapi import Depends, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field, StrictInt, StrictStr
from pymongo.errors import PyMongoError

from core import audit
from core import comms_features
from core import minor_block_notice as block_notice
from core.communication_commands import require_active
from core.minor_communication import (
    _active_guardian_ids,
    apply_minor_recipient_rules,
    audit_safe_minor_communication_metadata,
    message_guardian_minor_safeguarding_gate,
    message_minor_communication_gate,
    message_response_projection,
    resolve_minor_recipients,
)
from core.minor_safety import (
    WORKFLOW_MESSAGING,
    audit_safe_guardian_minor_metadata,
    guardian_minor_public_error_detail,
    load_guardian_minor_authority_rows,
)
from core.participant_inbox import HELD_CLASSES
from core.tenancy import resolve_barn_id

logger = logging.getLogger(__name__)

MAX_BODY = 10000
MAX_REASON = 300
MAX_VERSIONS = 20
REQUEST_ID = r"^[A-Za-z0-9_-]{6,128}$"
# The composer's own classes; formal notices, safeguarding classes and
# protected participant replies keep their own lineage and are never edited.
ORDINARY_CLASSES = {None, "", "ordinary", "ordinary_addressed", "direct"}
CLOSED_STATUSES = {"deleted", "discarded", "draft"}
# Participant replies, provider messages (their grant has its own lifecycle),
# deleted rows and the held classes the participant inbox also refuses
# (announcements, broadcasts, group messages, protected reports, formal
# notices) are never corrected here.
PROTECTED_MARKERS = ("inbox_root_id", "participant_reply_v1", "provider_message", "provider_user_id",
                     "deleted_at", "archived_at") + HELD_CLASSES


def enabled() -> bool:
    return comms_features.enabled(comms_features.MESSAGE_CORRECTIONS)


# FF-43-R004 PR 3b: with the correction record on, the new wording and its record are stored together or not at all.
CORRECTION_NOT_SAVED = {"code": "message_correction_not_saved", "message": "The correction wasn't saved. Try again."}
CORRECTION_UNCONFIRMED = {"code": "message_correction_unconfirmed",
                          "message": "The correction may not have been saved. Send it again: a correction that was "
                                     "saved isn't made twice."}
# A write conflict is tried again, a few times with short pauses.
_RECORD_ATTEMPTS = 3
_RECORD_PAUSES = (0.05, 0.2)


class _Landed:
    """A correction whose commit's answer was lost, found stored when the message was read back."""
    matched_count = 1


async def _update_with_record(db, query: Dict[str, Any], update: Dict[str, Any], record: Dict[str, Any],
                              request_id: str):
    """The new wording and its correction record (core/corrections.py) in one transaction: both or neither.

    Motor's ``with_transaction`` is not used, as for a send with files (core/provider_messaging): only a write
    conflict is tried again, a few times. Anything else stores nothing and is answered "not saved" (503). A commit
    whose answer is lost is read back: a correction found stored is answered as made; one not found asks for the same
    request again (503), which replays it if it was stored after all, so it is never made twice."""
    from core import corrections
    for attempt in range(_RECORD_ATTEMPTS):
        try:
            async with await db.client.start_session() as session:
                async with session.start_transaction():
                    result = await db.messages.update_one(query, update, session=session)
                    if result.matched_count == 1:
                        await corrections.write(db, record, session=session)
            return result
        except PyMongoError as error:
            if error.has_error_label("UnknownTransactionCommitResult"):
                if await _landed(db, query, request_id):
                    return _Landed()
                logger.error("message correction unconfirmed (%s)", type(error).__name__)
                raise HTTPException(503, dict(CORRECTION_UNCONFIRMED)) from error
            if error.has_error_label("TransientTransactionError") and attempt + 1 < _RECORD_ATTEMPTS:
                await asyncio.sleep(_RECORD_PAUSES[attempt])
                continue
            logger.error("message correction not saved (%s)", type(error).__name__)
            raise HTTPException(503, dict(CORRECTION_NOT_SAVED)) from error
    raise HTTPException(503, dict(CORRECTION_NOT_SAVED))   # unreachable: the last attempt raises or returns


async def _landed(db, query: Dict[str, Any], request_id: str) -> bool:
    """Whether this request's correction is stored, read after a commit whose answer was lost."""
    try:
        found = await db.messages.find_one({"id": query["id"], "barn_id": query["barn_id"],
                                            "correction_requests.request_id": request_id}, {"_id": 1})
    except PyMongoError:
        return False
    return found is not None


def _audit_context(record: Dict[str, Any]) -> Dict[str, Any]:
    """The audit row's context for a correction with a record: the author's own authority, the reason if one was
    given, and the record it names (FF-43-R004 PR 1's typed context)."""
    from core import corrections
    context: Dict[str, Any] = {"authority": dict(record["authority"]), "after": corrections.audit_reference(record)}
    if record["reason"] is not None:
        context["reason"] = dict(record["reason"])
    return context


class CorrectionIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    body: StrictStr = Field(min_length=1, max_length=MAX_BODY)
    reason: Optional[StrictStr] = Field(default=None, max_length=MAX_REASON)
    expected_version: StrictInt = Field(ge=1)
    request_id: StrictStr = Field(pattern=REQUEST_ID)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def current_version(row: Dict[str, Any]) -> int:
    value = row.get("correction_version")
    return value if isinstance(value, int) and value >= 1 else 1


def _eligible(user: Dict[str, Any], row: Dict[str, Any]) -> bool:
    """An ordinary addressed message by this author in their current barn."""
    uid = user.get("id")
    if not uid or row.get("from_user_id") != uid:
        return False
    if not row.get("barn_id") or row.get("barn_id") != resolve_barn_id(user):
        return False
    if any(row.get(key) for key in PROTECTED_MARKERS):
        return False
    if row.get("status") in CLOSED_STATUSES:
        return False
    if any(row.get(key) not in ORDINARY_CLASSES for key in ("communication_class", "message_class", "message_type")):
        return False
    # A role notice or a barn-wide notice reaches whoever reads it later; its
    # audience is not on the row, so the recipient rules cannot be re-checked.
    others = {str(x) for x in (row.get("participant_user_ids") or []) if x} - {str(uid)}
    if row.get("to_role") or (not row.get("to_user_id") and not others):
        return False
    return isinstance(row.get("body"), str)


def correctable(user: Dict[str, Any], row: Dict[str, Any]) -> bool:
    """The author may correct this row now (switch aside)."""
    return _eligible(user, row) and len(row.get("correction_versions") or []) < MAX_VERSIONS


def annotate(user: Dict[str, Any], rows: List[Dict[str, Any]], projected: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """The projected inbox rows gain ``can_correct`` (judged on the stored
    rows, whose recipients the projection hides) while the switch is on."""
    if enabled():
        for row, out in zip(rows, projected):
            out["can_correct"] = correctable(user, row)
    return projected


def _recipient_ids(row: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "participants": sorted({str(x) for x in (row.get("participant_user_ids") or []) if x}),
        "guardians": sorted({str(x) for x in (row.get("guardian_user_ids") or []) if x}),
        "to_user_id": str(row.get("to_user_id") or "") or None,
    }


def _originally_named(row: Dict[str, Any], sender_id: str) -> List[str]:
    """The people the sender named who the minor rule took off the row at send
    time (a guardian-only minor), from the stored private policy record."""
    policy = row.get("minor_recipient_policy") or {}
    named = {str(x) for x in (policy.get("held_from_user_ids") or []) if x}
    named |= {str(a.get("user_id")) for a in (policy.get("applied") or [])
              if isinstance(a, dict) and a.get("role") == "recipient" and a.get("user_id")}
    named.discard(sender_id)
    return sorted(named)


async def _recheck_care_contacts(db, actor: Dict[str, Any], row: Dict[str, Any]) -> None:
    """A horse-care message reaches only people who are still that horse's
    current care contacts for this sender; retained correspondence is not
    permission for new content."""
    if not row.get("horse_id"):
        return
    from core.message_recipients import recipient_scope
    scope = await recipient_scope(db, actor, str(row["horse_id"]))
    # Each contact already carries the guardians reached through that contact;
    # a minor cannot send in this horse-care mode at all.
    allowed = {str(actor["id"])}
    for contact in scope["contacts"]:
        allowed |= {str(x) for x in (contact.get("recipient_ids") or []) if x}
        allowed |= {str(x) for x in (contact.get("guardian_user_ids") or []) if x}
    stored = _recipient_ids(row)
    reached = set(stored["participants"]) | set(stored["guardians"]) | ({stored["to_user_id"]} if stored["to_user_id"] else set())
    if reached - allowed:
        raise HTTPException(409, {
            "code": "CARE_CONTACTS_CHANGED",
            "message": "Someone this message reached is no longer a care contact for this horse. Send a new message instead of correcting this one.",
        })


async def _current_guardians(db, barn_id: str, resolved: List[Dict[str, Any]], row: Dict[str, Any]) -> set:
    """Every current guardian of the minors this message concerns: those among
    its recipients (as resolved now) and the students it names."""
    from core.account_memberships import without_terminated_principals
    from core.safeguarding import guardian_notice_exceptions
    current = {str(g) for item in resolved for g in (item.get("guardian_user_ids") or []) if g}
    seen = {str(item.get("student_profile_id")) for item in resolved if item.get("student_profile_id")}
    named = {str(x) for x in [row.get("student_profile_id"), *(row.get("student_profile_ids") or [])] if x} - seen
    for sid in sorted(named):
        links, _ = await load_guardian_minor_authority_rows(db, barn_id=barn_id, student_profile_ids=[sid], workflow=WORKFLOW_MESSAGING)
        excluded = await guardian_notice_exceptions(db, sid)
        current |= {g for g in await without_terminated_principals(db, _active_guardian_ids(links)) if g not in excluded}
    return current


async def _recheck_recipients(db, user: Dict[str, Any], actor: Dict[str, Any], row: Dict[str, Any],
                              candidate: Dict[str, Any], request: Optional[Request]) -> None:
    held = _originally_named(row, str(user["id"]))
    # The gates see everyone the sender named, as they did at send time, so a
    # guardian-only minor taken off the row is still checked.
    gated = {**candidate, "participant_user_ids": sorted(set(_recipient_ids(row)["participants"]) | set(held))}
    # Founder C47: an author who may no longer message a minor cannot correct a message to one.
    from core.provider_messaging import require_sender_for_minors
    await require_sender_for_minors(db, actor, gated, request)
    gate = await message_minor_communication_gate(db=db, actor_user=actor, message=gated)
    if gate["decision"] != "allow":
        await audit.record(
            action="minor_communication.blocked", user=user, request=request,
            resource_type="message", resource_id=row["id"], outcome="denied", status_code=403,
            metadata=audit_safe_minor_communication_metadata(gate), _db=db,
        )
        notice = await block_notice.notify_sender(
            db, actor_user=user, internal_reason=gate.get("reason_code"),
            student_profile_ids=gate.get("student_profile_ids") or [])
        raise HTTPException(status_code=403, detail={
            "code": "COMMUNICATION_BLOCKED", "message": "Guardian must be included", "notice": notice})
    v11_gate = await message_guardian_minor_safeguarding_gate(db=db, actor_user=actor, message=gated)
    if v11_gate["decision"] != "allow":
        await audit.record(
            action="minor_communication.blocked", user=user, request=request,
            resource_type="message", resource_id=row["id"], outcome="denied", status_code=403,
            metadata=audit_safe_guardian_minor_metadata(v11_gate), _db=db,
        )
        detail = dict(guardian_minor_public_error_detail(v11_gate))
        detail["notice"] = await block_notice.notify_sender(
            db, actor_user=user, internal_reason=v11_gate.get("internal_reason_code"),
            student_profile_ids=v11_gate.get("student_profile_ids") or [])
        raise HTTPException(status_code=403, detail=detail)
    from core import minor_contact_restrictions as mcr
    ids = set(gated["participant_user_ids"]) | set(_recipient_ids(row)["guardians"])
    if row.get("to_user_id"):
        ids.add(str(row["to_user_id"]))
    ids.add(str(user["id"]))
    resolved = await resolve_minor_recipients(db, barn_id=actor["barn_id"], user_ids=sorted(ids))
    await mcr.enforce_for_sender(db, actor_user=actor, resolved=resolved, request=request)
    readdressed, _ = apply_minor_recipient_rules(gated, resolved, sender_user_id=str(user["id"]))
    # The rule only adds guardians; one still on the row whose link was revoked
    # or whose account ended must not receive the new wording either.
    guardians = await _current_guardians(db, actor["barn_id"], resolved, row)
    stale = set(_recipient_ids(row)["guardians"]) - guardians
    if stale or _recipient_ids(readdressed) != _recipient_ids(row):
        raise HTTPException(409, {
            "code": "RECIPIENTS_CHANGED",
            "message": "Who this message must reach has changed since it was sent. Send a new message instead of correcting this one.",
        })
    await _recheck_care_contacts(db, actor, row)


def _replay(row: Dict[str, Any], request_id: str, body: str, reason: Optional[str]) -> Optional[Dict[str, Any]]:
    """The stored row when this request id already made a correction; a 409
    when it made a different one; None when it is new."""
    landed = next((r for r in row.get("correction_requests") or [] if r.get("request_id") == request_id), None)
    if not landed:
        return None
    made = next((v for v in row.get("correction_versions") or [] if v.get("version") == landed.get("version")), None)
    if not made or made.get("body") != body or made.get("reason") != reason:
        raise HTTPException(409, "This request id was already used for a different correction.")
    return message_response_projection(row, viewer_id=row.get('from_user_id'))   # corrections are the author's own


async def correct(db, user: Dict[str, Any], message_id: str, payload: Dict[str, Any],
                  request: Optional[Request] = None) -> Dict[str, Any]:
    require_active(user)
    barn_id = resolve_barn_id(user)
    row = await db.messages.find_one({"id": message_id, "barn_id": barn_id, "from_user_id": user.get("id")}, {"_id": 0})
    if not row:
        raise HTTPException(404, "Message not found")
    if not _eligible(user, row):
        raise HTTPException(409, "This message cannot be corrected.")
    versions = list(row.get("correction_versions") or [])
    reason = (payload.get("reason") or "").strip() or None
    # A retried request that already landed answers with the stored row. The
    # request ids live in ``correction_requests``, which no response carries.
    replay = _replay(row, payload["request_id"], payload["body"], reason)
    if replay is not None:
        from core import attachment_scan
        return await attachment_scan.clean_attachments_of(db, replay)   # FF-31-R002 PR B
    if not correctable(user, row):
        raise HTTPException(409, "This message cannot be corrected.")
    version = current_version(row)
    if payload["expected_version"] != version:
        raise HTTPException(409, "This message changed since you opened it. Reload and try again.")
    body = payload["body"]
    if not body.strip():
        raise HTTPException(422, "Write the corrected message.")
    if body == row["body"]:
        raise HTTPException(422, "The corrected message is the same as the current one.")
    candidate = {**row, "body": body}
    actor = {**user, "barn_id": barn_id}
    await _recheck_recipients(db, user, actor, row, candidate, request)
    # FF-28-R008 (dormant, COMMS_FEATURES=contact_blocks): new wording is new contact, so a correction that would reach
    # someone who has blocked its author gets the neutral refusal. A correction made before the block replays above.
    from core import contact_blocks
    from core.message_notices import addressees
    await contact_blocks.refuse_if_blocked(db, barn_id=barn_id, sender_id=user.get("id"), recipient_ids=addressees(row))
    # FF-43-R004 PR 3b (the owner, 20 Dec, #1672): with IDENTITY_FEATURES=audit_context,correction_record_message on, the
    # correction's common record (core/corrections.py) is built now, so one that can't be made refuses the correction
    # before anything is written, and it is stored in the same transaction as the new wording. It names the versions
    # in correction_versions, never the text. Either switch off: as before, with no record and no transaction.
    from core import corrections
    record = None
    if corrections.kind_enabled("message"):
        record = corrections.build(
            kind="message", target={"resource_type": "message", "id": message_id, "barn_id": barn_id},
            fields=["body"], before={"version": version}, after={"version": version + 1},
            reason={"text": reason} if reason else None, user=user, authority={"kind": "self", "ref": user["id"]},
            retry_key=payload["request_id"])

    now = _now_iso()
    # FF-28-R001 Unread (the lead, #1978 comment 7689191370): the new wording is stamped before it is written, so no mark
    # covers it until it is marked visible after the update (core/message_unread.mark_visible).
    from core import message_unread
    visibility = message_unread.pending_visibility(row)
    if not versions:
        versions.append({"version": 1, "body": row["body"], "at": row.get("created_at"), "reason": None})
    entry = {"version": version + 1, "body": body, "at": now, "reason": reason}
    # CAS on the version and the stored wording, so two corrections (or a
    # correction racing any other edit) never overwrite one another.
    version_clause = {"correction_version": {"$in": [None, 1]}} if version == 1 else {"correction_version": version}
    query = {"id": message_id, "barn_id": barn_id, "from_user_id": user["id"], "body": row["body"], **version_clause}
    # The new wording is unread: an earlier acknowledgment does not count for it.
    update = {"$set": {"body": body, "correction_version": version + 1, "corrected_at": now, "read": False,
                       "correction_versions": versions + [entry], **visibility},
              "$push": {"correction_requests": {"request_id": payload["request_id"], "version": version + 1}}}
    if record is None:
        result = await db.messages.update_one(query, update)
    else:
        result = await _update_with_record(db, query, update, record, payload["request_id"])
    if result.matched_count != 1:
        # The same request may have landed from a concurrent retry.
        again = await db.messages.find_one({"id": message_id, "barn_id": barn_id, "from_user_id": user["id"]}, {"_id": 0})
        replay = _replay(again or {}, payload["request_id"], body, reason)
        if replay is not None:
            from core import attachment_scan
            return await attachment_scan.clean_attachments_of(db, replay)   # FF-31-R002 PR B
        raise HTTPException(409, "This message changed since you opened it. Reload and try again.")
    await message_unread.mark_visible(db, {"id": message_id, "barn_id": barn_id}, visibility)
    await audit.record(
        action="message.corrected", user=user, request=request, resource_type="message", resource_id=message_id,
        metadata={"version": version + 1, "reason_given": bool(reason)}, _db=db,
        **({"context": _audit_context(record)} if record is not None else {}),
    )
    from core import attachment_scan
    return message_response_projection(await attachment_scan.clean_attachments_of(
        db, await db.messages.find_one({"id": message_id}, {"_id": 0})), viewer_id=user.get('id'))


def register_routes(router, db, get_current_user) -> None:
    @router.post("/messages/{message_id}/corrections")
    async def correct_message(message_id: str, body: CorrectionIn, request: Request, response: Response,
                              user=Depends(get_current_user)):
        if not enabled():
            raise HTTPException(404, "Not found")
        response.headers["Cache-Control"] = "no-store, private"
        return await correct(db, user, message_id, body.model_dump(), request)
