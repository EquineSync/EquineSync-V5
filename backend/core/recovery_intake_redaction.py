"""Young riders' names withheld from private recovery copies of AI intake text (lead's option A, 1 Nov 2026).

Barn walk notes and voice transcripts withhold the name of every rider in the barn not known to be an adult
before they are hashed, stored or sent (core/ai_minor_names.INTAKE_REDACTED). The form that types them is kept by
private input recovery as the person types, so the server, which already decrypts each snapshot to validate it,
redacts the text and re-encrypts it under the same per-draft key with a fresh nonce before storing. A restored
draft therefore shows "the rider" where a young rider's name was typed: the lead's reversible call C18 for the
founder, narrowing FD-2026-10-14's "keep your input" for these forms only.

* ``ai_intake`` (the AI page): once a draft's ``sourceType`` has been ``barn_walk`` or ``voice_transcript``, every
  later save of that draft is redacted too, whatever its type now (``intake_redaction`` on the row, content-free),
  because the text on screen was typed under the redacted type. Redacted: ``sourceText``, ``prompt`` and every
  string in ``pendingCreate`` other than its identifiers.
* ``ai_workflow`` (the workflow panel): a source is redacted once it has been a walk or transcript (sticky by its
  ``client_id``), and a retained command attempt is redacted when it names a slot whose stored type is one or whose
  source is sticky. A retry stays a replay, because the server redacts a walk's or transcript's text before hashing
  the command anyway.
* The stickiness lasts for one draft: the content-free completion marker clears it, because the AI page reopens the
  same recovery row for its next, unrelated draft.
* Fail closed: if the redaction cannot run (too many riders to check, too long once names are withheld, a read
  error), the save is refused and nothing raw is stored. The person's text stays on their screen.
* Not changed: the copy the browser keeps on the device (IndexedDB), and backups taken before this change.
"""
from __future__ import annotations

from typing import Any, Dict, Optional, Tuple

from fastapi import HTTPException

from core.ai_minor_names import INTAKE_MAX, INTAKE_PROMPT_MAX, INTAKE_REDACTED, barn_minor_names, redactor

PENDING_IDENTIFIERS = {"state", "source_id", "started_at", "request_id"}  # the AI page's pendingCreate keys that are not text
FLAG = "intake_redaction"
SOURCES = "intake_redaction_sources"


def _kind(value):
    """A source type as the AI routes read it (services.ai_draft_extractor.normalize_source_type)."""
    return value.strip().lower() if isinstance(value, str) else value


def _in_scope(value):
    return _kind(value) in INTAKE_REDACTED


def refused(message="This draft can't be kept privately right now. Your text is still on this screen: submit it, or keep the screen open."):
    raise HTTPException(422, {"code": "recovery_redaction_unavailable", "message": message})


def _text(clean, value, limit):
    if not isinstance(value, str) or not value:
        return value
    words = clean(value, None)
    if len(words) > limit:
        refused("This draft is too long to keep privately once young riders' names are withheld. Shorten it, or submit it now.")
    return words


async def _clean(db, user):
    return redactor(await barn_minor_names(db, user))


def _fields(clean, value, limits):
    """Only the text fields present: an absent field stays absent."""
    return {**value, **{k: _text(clean, value[k], limit) for k, limit in limits.items() if k in value}}


async def _intake(db, user, row, payload):
    if not (row.get(FLAG) or _in_scope(payload.get("sourceType"))):
        return payload, None
    clean = await _clean(db, user)
    out = _fields(clean, payload, {"sourceText": INTAKE_MAX, "prompt": INTAKE_PROMPT_MAX})
    pending = payload.get("pendingCreate")
    if isinstance(pending, dict):
        out["pendingCreate"] = {k: v if k in PENDING_IDENTIFIERS else _text(clean, v, INTAKE_MAX) for k, v in pending.items()}
    return out, {FLAG: True}


async def _workflow(db, user, row, payload):
    sticky = set(row.get(SOURCES) or [])
    sources = payload.get("sources") if isinstance(payload.get("sources"), list) else []
    for source in sources:
        if isinstance(source, dict) and _in_scope(source.get("source_type")) and source.get("client_id"):
            sticky.add(str(source["client_id"]))
    slots = set()
    workflow_id = payload.get("workflowId")
    if workflow_id:
        stored = await db.ai_workflows.find_one({"_id": workflow_id, "user_id": user.get("id")}, {"_id": 0, "sources": 1})
        for slot in (stored or {}).get("sources") or []:
            if not isinstance(slot, dict):
                continue
            if _in_scope(slot.get("source_type")) or (slot.get("client_id") and str(slot["client_id"]) in sticky):
                slots.add(slot.get("id"))
                if slot.get("client_id"):
                    sticky.add(str(slot["client_id"]))

    def redacted(source):  # a walk or transcript now, or once (sticky); a source without a client id by its type alone
        return isinstance(source, dict) and (_in_scope(source.get("source_type"))
                                             or (bool(source.get("client_id")) and str(source["client_id"]) in sticky))
    if not sticky and not slots and not any(redacted(s) for s in sources):
        return payload, None
    clean = await _clean(db, user)
    limits = {"source_text": INTAKE_MAX, "prompt": INTAKE_PROMPT_MAX}
    out = dict(payload)
    if "sources" in payload:
        out["sources"] = [_fields(clean, s, limits) if redacted(s) else s for s in sources]
    attempts = payload.get("attempts")
    if isinstance(attempts, dict):
        kept = {}
        for name, entry in attempts.items():
            body = (entry or {}).get("body") if isinstance(entry, dict) else None
            inner = (body or {}).get("payload") if isinstance(body, dict) else None
            if isinstance(inner, dict) and inner.get("source_slot_id") in slots:
                inner = _fields(clean, inner, limits)
                entry = {**entry, "body": {**body, "payload": inner}}
            kept[name] = entry
        out["attempts"] = kept
    return out, {SOURCES: sorted(sticky)}


async def redact_snapshot(db, user, row, payload) -> Tuple[Dict[str, Any], Optional[Dict[str, Any]], bool]:
    """The payload to store, the content-free row fields to set (or None), and whether the payload was redacted
    and so must be re-encrypted. The completion marker is stored as sent and ends the draft's stickiness."""
    adapter = row.get("adapter")
    if adapter not in ("ai_intake", "ai_workflow") or not isinstance(payload, dict):
        return payload, None, False
    if "_recovery_completed" in payload:
        ended = {k: v for k, v in ((FLAG, False), (SOURCES, [])) if row.get(k)}
        return payload, ended or None, False
    try:
        out, fields = await (_intake if adapter == "ai_intake" else _workflow)(db, user, row, payload)
        return out, fields, fields is not None
    except HTTPException as exc:
        if isinstance(exc.detail, dict) and exc.detail.get("code") == "recovery_redaction_unavailable":
            raise
        refused()  # too many riders to check, or any other refusal: never store the raw text
    except Exception:
        refused()
