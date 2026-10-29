"""Live DocuSign envelope sending (FF-30-R006), founder rows D1-D5, 28 Oct 2026.

Dormant: nothing is sent unless ``COMMS_FEATURES`` names ``docusign_send``,
and even then an envelope leaves the platform only in one of two modes:

* **sandbox**: the existing sandbox configuration passes
  (``document_signing.docusign_sandbox_ready``: demo hosts, sandbox flag,
  sandbox signer inbox). Every signer's email is replaced by the sandbox
  inbox, so a staging send never reaches a real participant.
* **live**: ``DOCUSIGN_LIVE_ENVELOPES_ENABLED=true`` *and* the live DocuSign
  hosts. That flag stays unset on production until the founder lifts the
  pilot stop rules ("Legal signature sends", "DocuSign production
  envelopes", PILOT_EVIDENCE_PRIVACY_PROTOCOL.md).

Founder rows:

* D1: boarding agreements, lease agreements, liability waivers and releases,
  and training and lesson contracts go to DocuSign; anything else stays an
  in-app acknowledgement (``SEND_TYPES``; lease has no document type yet).
* D3: for a minor, any one verified guardian signs and the minor never does.
  The guardian must hold a current guardian link, checked at send through the
  same guardian guard as every other document action; an account link never
  stands in for a guardian.

What is signed is the barn's stored agreement text (FF-30-R012, core/
agreement_texts.py), the current verified version rendered to a PDF here,
never a provider-side template: the envelope records the version and the
hash of both the text and the PDF.

Creating an envelope is idempotent. A request is claimed with a
compare-and-set (one attempt at a time), the envelope carries the request id
as a hidden custom field, and an attempt that follows an earlier unfinished
one first asks DocuSign for an envelope with that field and adopts it rather
than creating a second.
"""
from __future__ import annotations

import base64
import hashlib
import html
import io
import os
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Mapping, Optional
from urllib.parse import urlparse

FEATURE = "docusign_send"
LIVE_FLAG = "DOCUSIGN_LIVE_ENVELOPES_ENABLED"
LIVE_AUTH_SERVER = "account.docusign.com"
MODE_OFF, MODE_SANDBOX, MODE_LIVE, MODE_MISCONFIGURED = "off", "sandbox", "live", "misconfigured"

# D1. Liability waivers and releases: both waiver types. Training and lesson
# contracts: the lesson program agreement and the trainer service agreement.
# Founder, 28 Oct: the media/photo release and the emergency vet
# authorization go to DocuSign too.
SEND_TYPES = frozenset({
    "boarding_facility_services_agreement",
    "media_photo_release",
    "emergency_vet_authorization",
    "general_liability_waiver",
    "minor_participant_liability_waiver",
    "lesson_program_agreement",
    "trainer_service_provider_agreement",
})
FACILITY_COUNTERSIGNER_ROLES = frozenset({"admin", "barn_manager", "barn_owner"})

SEND_FIELD = "docusign_send"
CLAIMED, SENT, FAILED = "claimed", "sent", "failed"
# An attempt that has not finished after this long is taken to have stopped;
# the next attempt looks for its envelope before creating one.
CLAIM_STALE_AFTER = timedelta(minutes=10)
REQUEST_ID_FIELD = "equinesync_request_id"
ATTEMPT_ID_FIELD = "equinesync_attempt_id"
MAX_TEXT_BYTES = 400_000


class SendRefused(Exception):
    """A send that must not go ahead, with the HTTP status and a stable code."""

    def __init__(self, status: int, code: str, message: str):
        super().__init__(message)
        self.status, self.code, self.message = status, code, message


def enabled() -> bool:
    from core import comms_features
    return comms_features.enabled(FEATURE)


def _env(env: Optional[Mapping[str, str]]) -> Mapping[str, str]:
    return env if env is not None else os.environ


def _live_hosts(env: Mapping[str, str]) -> bool:
    """The live DocuSign REST root, read the same way by both URL parsers: a
    value the standard library and urllib3 (what requests sends to) would
    read as different hosts is refused, as is any userinfo, port or extra."""
    from urllib3.util import parse_url
    from core.document_signing import docusign_auth_server, docusign_base_url
    raw = docusign_base_url(env)
    if any(ch in raw for ch in "\\@ \t\r\n") or docusign_auth_server(env) != LIVE_AUTH_SERVER:
        return False
    try:
        base, other = urlparse(raw), parse_url(raw)
        host, port = (base.hostname or "").lower(), base.port
    except ValueError:  # urllib3's LocationParseError is a ValueError too: a malformed root is not live
        return False
    return (base.scheme == "https" and host == (other.host or "").lower() and port is None and other.port is None
            and host.endswith(".docusign.net") and host != "demo.docusign.net"
            and base.path.rstrip("/") == "/restapi" and not base.query and not base.params and not base.fragment)


def mode(env: Optional[Mapping[str, str]] = None) -> str:
    """Which envelopes this deployment may send: off, sandbox or live. A live
    flag without live hosts and full credentials is misconfigured, never a
    silent fall back to sandbox."""
    from core.document_signing import docusign_missing_required_env, docusign_sandbox_ready
    e = _env(env)
    if not enabled():
        return MODE_OFF
    if (e.get(LIVE_FLAG) or "").strip().lower() == "true":
        return MODE_LIVE if _live_hosts(e) and not docusign_missing_required_env(e) else MODE_MISCONFIGURED
    return MODE_SANDBOX if docusign_sandbox_ready(e)[0] else MODE_OFF


def _now() -> datetime:
    return datetime.now(timezone.utc)


# ------------------------------------------------------------------ signers

def is_minor(doc: Dict[str, Any], student: Optional[Dict[str, Any]]) -> bool:
    """A guardian signs when either the request or the student's own record
    says minor (or age unknown): a stored "adult" never overrides a minor
    birthdate (core/minor_safety.minor_status_for_student)."""
    from core.minor_safety import minor_status_for_student, requires_guardian
    return requires_guardian(doc.get("minor_status")) or bool(student and requires_guardian(minor_status_for_student(student)))


def countersigner_plan(doc: Dict[str, Any], sender: Dict[str, Any],
                       facility_countersigner_user_id: Optional[str]) -> Optional[Dict[str, str]]:
    """The barn's countersigner, where the document type needs one: the
    named manager, else the sender."""
    from core.document_workflows import SIGNER_FACILITY_COUNTERSIGNER
    if SIGNER_FACILITY_COUNTERSIGNER not in (doc.get("signer_roles") or []):
        return None
    return {"role": "facility_countersigner", "user_id": str(facility_countersigner_user_id or sender.get("id") or "").strip()}


async def load_signers(db, plan: List[Dict[str, str]], *, barn_id: str) -> List[Dict[str, Any]]:
    """The plan's people, in routing order. Each must be a current account
    with an email address; the countersigner is one of this barn's managers."""
    from core.account_memberships import principal_is_current
    if len({p["user_id"] for p in plan}) != len(plan):
        raise SendRefused(422, "signer_repeated", "One person cannot sign in two places on the same agreement.")
    rows = {u["id"]: u for u in await db.users.find(
        {"id": {"$in": [p["user_id"] for p in plan]}},
        {"_id": 0, "id": 1, "full_name": 1, "email": 1, "role": 1, "barn_id": 1,
         "account_status": 1, "status": 1, "role_status": 1, "disabled": 1}).to_list(len(plan))}
    signers = []
    for order, p in enumerate(plan, start=1):
        row = rows.get(p["user_id"])
        if not row or not principal_is_current(row) or not str(row.get("email") or "").strip():
            raise SendRefused(409, "signer_unavailable", "A signer's account is not current or has no email address.")
        if p["role"] == "facility_countersigner" and (
                row.get("role") not in FACILITY_COUNTERSIGNER_ROLES or row.get("barn_id") != barn_id):
            raise SendRefused(422, "countersigner_not_barn_management",
                              "The barn's countersigner is one of this barn's managers.")
        signers.append({"role": p["role"], "user_id": p["user_id"], "name": str(row.get("full_name") or row["email"]).strip(),
                        "email": str(row["email"]).strip(), "routing_order": order})
    return signers


async def resolve_signers(db, *, doc: Dict[str, Any], barn_id: str, sender: Dict[str, Any],
                          student: Optional[Dict[str, Any]],
                          facility_countersigner_user_id: Optional[str]) -> List[Dict[str, Any]]:
    """An adult's agreement: the subject signs, then the barn's countersigner
    where the document type needs one. A minor's agreement goes to every
    verified guardian instead (core/guardian_envelopes.py)."""
    if is_minor(doc, student):
        raise SendRefused(422, "minor_goes_to_guardians", "An agreement about a minor is sent to each verified guardian.")
    subject = str(doc.get("subject_user_id") or (student or {}).get("user_id") or "").strip()
    if not subject:
        raise SendRefused(422, "subject_account_required", "The person who signs needs an EquineSync account.")
    plan = [{"role": "subject", "user_id": subject}]
    counter = countersigner_plan(doc, sender, facility_countersigner_user_id)
    return await load_signers(db, plan + ([counter] if counter else []), barn_id=barn_id)


# ---------------------------------------------------------------- document

def _anchor(kind: str, order: int) -> str:
    return f"/es_{kind}_{order}/"


ANCHOR_PREFIX = "/es_"


def render_pdf(*, title: str, text: str, reference: Dict[str, Any], signers: List[Dict[str, Any]]) -> bytes:
    """The stored agreement text, as written, with one signature block per
    signer. DocuSign places its tabs on the hidden anchors in each block, and
    on every other match, so text or a name carrying the anchor prefix is
    refused rather than signed in the wrong place."""
    import pymupdf
    if len(text.encode()) > MAX_TEXT_BYTES:
        raise SendRefused(409, "agreement_text_too_large", "This agreement text is too large to send.")
    if any(ANCHOR_PREFIX in value.lower() for value in [text, title, *(s["name"] for s in signers)]):
        raise SendRefused(409, "reserved_marker_in_text",
                          f"The agreement text, its title or a signer's name contains '{ANCHOR_PREFIX}', which signing reserves.")
    blocks = "".join(
        f'<div class="sign"><p>{html.escape(s["role"].replace("_", " ").capitalize())}: {html.escape(s["name"])}</p>'
        f'<p>Signature: <span class="anchor">{_anchor("sig", s["routing_order"])}</span></p>'
        f'<p>Date: <span class="anchor">{_anchor("date", s["routing_order"])}</span></p></div>'
        for s in signers)
    content = (f'<html><body><h1>{html.escape(title)}</h1>'
               f'<p class="ref">Agreement text version {html.escape(str(reference["version"]))} · '
               f'sha256 {html.escape(reference["sha256"])}</p>'
               f'<div class="text">{html.escape(text)}</div>{blocks}</body></html>')
    style = '''body { font-family: sans-serif; font-size: 10.5pt; line-height: 1.4; color: #182824; }
      h1 { font-size: 18pt; margin: 4pt 0 8pt; } .ref { font-size: 8pt; color: #555; }
      .text { white-space: pre-wrap; margin: 10pt 0 18pt; }
      .sign { border-top: .6pt solid #999; padding-top: 8pt; margin-top: 14pt; page-break-inside: avoid; }
      .anchor { color: #ffffff; font-size: 6pt; }'''
    story = pymupdf.Story(html=content, user_css=style)
    output = io.BytesIO()
    writer = pymupdf.DocumentWriter(output)
    page = pymupdf.paper_rect("letter")
    try:
        for _ in range(300):
            device = writer.begin_page(page)
            more, _ = story.place(page + (54, 54, -54, -54))
            story.draw(device)
            writer.end_page()
            if not more:
                break
        else:
            raise SendRefused(409, "agreement_text_too_large", "This agreement text is too long to send.")
    finally:
        writer.close()
    return output.getvalue()


# ------------------------------------------------------------ DocuSign REST

def _session(env: Mapping[str, str]) -> Dict[str, str]:
    from core.document_signing import docusign_base_url, request_docusign_access_token
    token = request_docusign_access_token(env)["access_token"]
    return {"base": f"{docusign_base_url(env)}/v2.1/accounts/{env['DOCUSIGN_ACCOUNT_ID'].strip()}",
            "auth": f"Bearer {token}"}


def find_envelopes(env: Mapping[str, str], *, request_id: str, since: datetime, timeout: int = 15) -> List[Dict[str, str]]:
    """Every envelope (not voided) an earlier attempt created for this request,
    oldest first, each with the attempt that created it. Raises RuntimeError
    when DocuSign cannot be asked."""
    import requests
    s = _session(env)
    response = requests.get(f"{s['base']}/envelopes", headers={"Authorization": s["auth"]}, timeout=timeout,
                            params={"from_date": since.strftime("%Y-%m-%dT%H:%M:%SZ"),
                                    "custom_field": f"{REQUEST_ID_FIELD}={request_id}", "include": "custom_fields"})
    try:
        payload = response.json()
    except ValueError:
        payload = {}
    if response.status_code != 200:
        raise RuntimeError("docusign_envelope_lookup_failed")
    found = []
    for row in payload.get("envelopes") or []:
        if not row.get("envelopeId") or str(row.get("status") or "").lower() in {"voided", "deleted"}:
            continue
        fields = {f.get("name"): f.get("value") for f in ((row.get("customFields") or {}).get("textCustomFields") or [])}
        if fields.get(REQUEST_ID_FIELD) not in (None, request_id):
            continue
        found.append({"envelope_id": str(row["envelopeId"]), "status": str(row.get("status") or "sent").lower(),
                      "attempt_id": fields.get(ATTEMPT_ID_FIELD), "created": str(row.get("createdDateTime") or "")})
    return sorted(found, key=lambda r: r["created"])


def void_envelope(env: Mapping[str, str], envelope_id: str, *, reason: str, timeout: int = 15) -> str:
    """Void a sent envelope. Returns "voided", or "not_voidable" when DocuSign
    says it can no longer be voided (already completed, declined or voided).
    Raises RuntimeError when DocuSign cannot be asked."""
    import requests
    s = _session(env)
    response = requests.put(f"{s['base']}/envelopes/{envelope_id}", timeout=timeout,
                            json={"status": "voided", "voidedReason": reason[:200]},
                            headers={"Authorization": s["auth"], "Content-Type": "application/json"})
    if response.status_code in (200, 201):
        return "voided"
    try:
        code = str((response.json() or {}).get("errorCode") or "")
    except ValueError:
        code = ""
    # Final only when DocuSign says the envelope's state cannot be voided
    # (completed, declined, already voided). A token problem, a rate limit or
    # a timeout is retried.
    invalid_state = "INVALID_STATE" in code or "CANNOT_VOID" in code or code == "ENVELOPE_INVALID_STATUS"
    if response.status_code in (400, 409, 412) and invalid_state:
        return "not_voidable"
    if response.status_code == 404 or code == "ENVELOPE_DOES_NOT_EXIST":
        return "not_voidable"   # no such envelope: nothing left to void
    raise RuntimeError("docusign_void_failed")


class EnvelopeRejected(RuntimeError):
    """DocuSign answered no (4xx): nothing was created, the attempt may be retried."""


def create_envelope(env: Mapping[str, str], body: Dict[str, Any], timeout: int = 30) -> Dict[str, str]:
    """Create and send the envelope. EnvelopeRejected when DocuSign refused it;
    any other failure leaves the outcome unknown (RuntimeError)."""
    import requests
    s = _session(env)
    response = requests.post(f"{s['base']}/envelopes", json=body, timeout=timeout,
                             headers={"Authorization": s["auth"], "Content-Type": "application/json"})
    try:
        payload = response.json()
    except ValueError:
        payload = {}
    if 400 <= response.status_code < 500:
        raise EnvelopeRejected(str(payload.get("errorCode") or "docusign_envelope_rejected"))
    if response.status_code not in (200, 201) or not payload.get("envelopeId"):
        raise RuntimeError("docusign_envelope_outcome_unknown")
    return {"envelope_id": str(payload["envelopeId"]), "status": str(payload.get("status") or "sent").lower()}


def envelope_body(*, title: str, pdf: bytes, signers: List[Dict[str, Any]], request_id: str, attempt_id: str,
                  sandbox_inbox: Optional[str]) -> Dict[str, Any]:
    recipients = []
    for s in signers:
        order = s["routing_order"]
        recipients.append({
            "email": sandbox_inbox or s["email"], "name": s["name"],
            "recipientId": str(order), "routingOrder": str(order),
            "tabs": {"signHereTabs": [{"anchorString": _anchor("sig", order), "anchorUnits": "pixels", "anchorCaseSensitive": "true",
                                       "anchorXOffset": "0", "anchorYOffset": "0", "anchorIgnoreIfNotPresent": "false"}],
                     "dateSignedTabs": [{"anchorString": _anchor("date", order), "anchorUnits": "pixels", "anchorCaseSensitive": "true",
                                         "anchorXOffset": "0", "anchorYOffset": "0"}]},
        })
    subject = f"Please sign: {title}"
    if sandbox_inbox:
        subject = f"[Sandbox] {subject}"
    return {
        "emailSubject": subject[:100],
        "status": "sent",
        "documents": [{"documentBase64": base64.b64encode(pdf).decode("ascii"), "name": f"{title[:90]}.pdf",
                       "fileExtension": "pdf", "documentId": "1"}],
        "recipients": {"signers": recipients},
        "customFields": {"textCustomFields": [
            {"name": REQUEST_ID_FIELD, "value": request_id, "show": "false"},
            {"name": ATTEMPT_ID_FIELD, "value": attempt_id, "show": "false"},
        ]},
    }


# ------------------------------------------------------------------- send

async def send(db, *, collection: str, doc: Dict[str, Any], title: str, text_row: Dict[str, Any],
               signers: List[Dict[str, Any]], send_mode: str, extra_update: Dict[str, Any],
               env: Optional[Mapping[str, str]] = None) -> Dict[str, Any]:
    """Claim the request, find or create its one envelope, and record it.
    Returns the fields written. Raises SendRefused.

    An attempt whose outcome DocuSign did not confirm is kept in
    ``uncertain`` (with what it sent) until an envelope is found or the
    lookup shows there is none; claims never overwrite it. A later attempt
    looks up every envelope carrying the request id since the first
    uncertain attempt and adopts the oldest, recorded with what the attempt
    that created it sent."""
    import asyncio
    from core import agreement_text_receipts as receipts
    from core import agreement_texts as texts
    from core.document_signing import DOCUSIGN_SANDBOX_SIGNER_EMAIL
    from core.document_workflows import provider_status_to_local_status
    from pymongo import ReturnDocument
    e = _env(env)
    sandbox_inbox = e.get(DOCUSIGN_SANDBOX_SIGNER_EMAIL, "").strip() if send_mode == MODE_SANDBOX else None
    if send_mode == MODE_SANDBOX and not sandbox_inbox:
        raise SendRefused(409, "sandbox_inbox_missing", "The sandbox signer inbox is not configured.")
    pdf_bytes = await asyncio.to_thread(render_pdf, title=title, text=text_row["text"],
                                        reference=texts.reference(text_row), signers=signers)
    contents = {"text": texts.reference(text_row), "pdf_sha256": hashlib.sha256(pdf_bytes).hexdigest(),
                "signers": [{"role": s["role"], "user_id": s["user_id"], "routing_order": s["routing_order"]} for s in signers],
                "mode": send_mode}
    now = _now()
    attempt_id = uuid.uuid4().hex
    key = {"id": doc["id"], "barn_id": doc["barn_id"], "provider_envelope_id": None}
    mine = {**key, f"{SEND_FIELD}.attempt_id": attempt_id}
    before = await db[collection].find_one_and_update(
        {**key, "$or": [{f"{SEND_FIELD}.state": {"$nin": [CLAIMED, SENT]}},
                        {f"{SEND_FIELD}.state": CLAIMED, f"{SEND_FIELD}.claimed_at": {"$lt": (now - CLAIM_STALE_AFTER).isoformat()}}]},
        # Write-ahead: this attempt is uncertain from the moment it is
        # claimed, so a crash, a cancellation or a failed write anywhere after
        # the POST still leaves a record the next attempt looks up.
        {"$set": {f"{SEND_FIELD}.state": CLAIMED, f"{SEND_FIELD}.attempt_id": attempt_id,
                  f"{SEND_FIELD}.claimed_at": now.isoformat()},
         "$push": {f"{SEND_FIELD}.uncertain": {"attempt_id": attempt_id, "claimed_at": now.isoformat(), "contents": contents}},
         "$inc": {f"{SEND_FIELD}.attempts": 1}},
        projection={"_id": 0, SEND_FIELD: 1}, return_document=ReturnDocument.BEFORE)
    if before is None:
        current = await db[collection].find_one({"id": doc["id"], "barn_id": doc["barn_id"]},
                                                {"_id": 0, SEND_FIELD: 1, "provider_envelope_id": 1})
        if (current or {}).get("provider_envelope_id") or ((current or {}).get(SEND_FIELD) or {}).get("state") == SENT:
            raise SendRefused(409, "already_sent", "This agreement has already been sent for signature.")
        raise SendRefused(409, "send_in_progress", "This agreement is being sent. Check again in a few minutes.")
    earlier_send = before.get(SEND_FIELD) or {}
    uncertain = list(earlier_send.get("uncertain") or [])     # earlier attempts only (BEFORE this claim)

    found, sent_contents, extra = None, contents, []
    if uncertain:
        since = min(datetime.fromisoformat(u["claimed_at"]) for u in uncertain) - timedelta(days=1)
        try:
            envelopes_found = await asyncio.to_thread(find_envelopes, e, request_id=doc["id"], since=since)
        except Exception:  # noqa: BLE001 - without an answer, creating could make a second envelope
            # Release at once (the uncertain attempts stay recorded), so the next try looks again.
            await db[collection].update_one(mine, {"$set": {f"{SEND_FIELD}.state": "unresolved"}})
            raise SendRefused(502, "docusign_unreachable",
                              "DocuSign could not be checked for an earlier attempt. Nothing was sent; try again later.")
        if envelopes_found:
            found, extra = envelopes_found[0], [r["envelope_id"] for r in envelopes_found[1:]]
            by_attempt = {u.get("attempt_id"): u.get("contents") for u in uncertain}
            sent_contents = by_attempt.get(found.get("attempt_id")) or {"text": None, "pdf_sha256": None,
                                                                        "signers": None, "mode": None}
    if found is None:
        body = envelope_body(title=title, pdf=pdf_bytes, signers=signers, request_id=doc["id"], attempt_id=attempt_id,
                             sandbox_inbox=sandbox_inbox)
        try:
            created = await asyncio.to_thread(create_envelope, e, body)
        except EnvelopeRejected:
            # DocuSign said no, so nothing exists for this attempt; earlier
            # uncertain ones were looked up and are absent too.
            await db[collection].update_one(mine, {"$set": {f"{SEND_FIELD}.state": FAILED,
                                                            f"{SEND_FIELD}.failed_at": _now().isoformat(),
                                                            f"{SEND_FIELD}.uncertain": []}})
            raise SendRefused(502, "docusign_rejected", "DocuSign refused the envelope. Nothing was sent.")
        except Exception:  # noqa: BLE001 - already uncertain (write-ahead), so the next attempt looks first
            raise SendRefused(502, "docusign_outcome_unknown",
                              "DocuSign did not confirm the envelope. Try again in ten minutes; it will not be sent twice.")
        found = {**created, "attempt_id": attempt_id}
    stamp = _now().isoformat()
    provider_status = found["status"] or "sent"
    local_status = provider_status_to_local_status(provider_status)
    text_ref = sent_contents.get("text")
    update = {
        "provider_envelope_id": found["envelope_id"], "provider_status": provider_status,
        "status": local_status, "local_status": local_status, "updated_at": stamp,
        f"{SEND_FIELD}.state": SENT, f"{SEND_FIELD}.sent_at": stamp, f"{SEND_FIELD}.uncertain": [],
        f"{SEND_FIELD}.sent": sent_contents, f"{SEND_FIELD}.adopted_earlier_envelope": found.get("attempt_id") != attempt_id,
        receipts.ENVELOPE_FIELD: ({"state": receipts.RECORDED, **text_ref, "provider_template_id": None, "recorded_at": stamp,
                                   "rendered_pdf_sha256": sent_contents.get("pdf_sha256")}
                                  if text_ref else {"state": receipts.LOOKUP_FAILED, "provider_template_id": None,
                                                    "recorded_at": stamp}),
        **extra_update,
    }
    if local_status == "provider_attention":
        update["provider_attention"] = True
    result = await db[collection].update_one(mine, {"$set": update})
    if result.matched_count != 1:
        if found.get("attempt_id") == attempt_id:
            # This attempt's envelope exists but another attempt recorded first: keep it visible.
            await db[collection].update_one(
                {"id": doc["id"], "barn_id": doc["barn_id"], "provider_envelope_id": {"$ne": found["envelope_id"]}},
                {"$addToSet": {f"{SEND_FIELD}.extra_envelope_ids": found["envelope_id"]}})
        raise SendRefused(409, "send_superseded", "Another attempt recorded this agreement's envelope first.")
    # More than one envelope carries this request (attempts overlapped): the
    # oldest is recorded and staff see the others to void them. Edited in
    # place, never rewritten, so a late attempt's own addition is not lost,
    # and the recorded envelope is pulled last so it is never listed.
    here = {"id": doc["id"], "barn_id": doc["barn_id"]}
    others = [e for e in extra if e != found["envelope_id"]]
    if others:
        await db[collection].update_one(here, {"$addToSet": {f"{SEND_FIELD}.extra_envelope_ids": {"$each": others}}})
    await db[collection].update_one(here, {"$pull": {f"{SEND_FIELD}.extra_envelope_ids": found["envelope_id"]}})
    recorded = await db[collection].find_one(here, {"_id": 0})
    await receipts.record_receipt(db, collection, recorded, local_status=local_status, now=stamp)
    return update
