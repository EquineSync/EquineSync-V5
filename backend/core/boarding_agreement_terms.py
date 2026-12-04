"""Fixed terms offered in an adult owner's boarding envelope (FF-30-R008)."""
import hashlib
import json
from datetime import date

from fastapi import HTTPException

from core import comms_features

DOCUMENT_TYPE = "boarding_facility_services_agreement"


def enabled():
    return comms_features.enabled("boarding_agreement_terms")


def valid_term(term):
    if not isinstance(term, dict) or set(term) != {"effective_from", "effective_through", "continuation"}:
        return False
    start, end = term["effective_from"], term["effective_through"]
    try:
        # The round trip excludes compact dates, week dates and timestamps.
        return (date.fromisoformat(start).isoformat() == start and date.fromisoformat(end).isoformat() == end
                and start <= end and term["continuation"] == "none")
    except (TypeError, ValueError):
        return False


async def validate_offer(db, term, *, template, minor_status, subject_id):
    from core.facility_maintenance import barn_principal

    if not enabled():
        raise HTTPException(422, "New fixed-term boarding offers are paused.")
    if template["document_type"] != DOCUMENT_TYPE or minor_status != "adult" or not subject_id:
        raise HTTPException(422, "Fixed boarding terms require an adult horse owner's boarding agreement.")
    if not valid_term(term):
        raise HTTPException(422, "Enter both boarding dates as YYYY-MM-DD, with the end on or after the effective "
                            "date and no continuation.")
    owner = await barn_principal(db, template["barn_id"], subject_id)
    if not owner or owner["role"] != "horse_owner":
        raise HTTPException(422, "Choose a current horse owner at this barn for a fixed-term boarding agreement.")


def offer_digest(row, contents):
    # The request exists before its envelope ID does. The provider carries the
    # attempt ID, including on recovery. Its frozen PDF identifies the exact
    # document rendered for these signers under this version of the template.
    material = {"barn_id": row["barn_id"], "request_id": row["id"], "template_id": row["template_id"],
                **{key: contents[key] for key in ("boarding_term", "attempt_id", "text", "pdf_sha256",
                                                  "signers", "mode", "account_id")}}
    return hashlib.sha256(json.dumps(material, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def accepted_fact(row, envelope, copy):
    """Called only after checking both recipients, completion time, and keeping both files."""
    from core.docusign_envelopes import ATTEMPT_ID_FIELD

    sent = (row.get("docusign_send") or {}).get("sent") or {}
    fields = {f.get("name"): f.get("value") for f in (envelope.get("customFields") or {}).get("textCustomFields", [])}
    if (not sent.get("attempt_id") or fields.get(ATTEMPT_ID_FIELD) != sent["attempt_id"]
            or envelope.get("envelopeId") != row["provider_envelope_id"]):
        return None
    # In sandbox both recipients use one inbox. The recipient IDs assigned
    # on the outbound envelope identify their distinct signing positions.
    recipients = envelope["recipients"]["signers"]
    if any(str(s.get("recipientId")) != str(s.get("routingOrder")) for s in recipients):
        return None
    return _fact_from_proof(row, sent, copy)


def _fact_from_proof(row, sent, copy):
    term = sent.get("boarding_term")
    if not valid_term(term) or row.get("document_type") != DOCUMENT_TYPE or row.get("guardian_envelope_of"):
        return None
    signers = sent.get("signers") or []
    if ([s.get("role") for s in signers] != ["subject", "facility_countersigner"]
            or not all(s.get("user_id") for s in signers) or signers[0]["user_id"] != row.get("subject_user_id")
            or [s.get("routing_order") for s in signers] != [1, 2]):
        return None
    evidence = copy.get("signers") or []
    if ([s.get("routing_order") for s in evidence] != [1, 2] or not all(s.get("signed_at") for s in evidence)
            or not all(copy.get(k) for k in ("envelope_completed_at", "document_sha256", "certificate_sha256"))):
        return None
    text = sent.get("text") or {}
    if (text.get("template_id") != row["template_id"] or not text.get("version_id") or not text.get("sha256")
            or not sent.get("attempt_id") or not sent.get("pdf_sha256") or not sent.get("mode") or not sent.get("account_id")
            or sent.get("offer_sha256") != offer_digest(row, sent)):
        return None
    return {**term, "barn_id": row["barn_id"], "request_id": row["id"], "template_id": text["template_id"],
            "version_id": text["version_id"], "text_sha256": text["sha256"], "pdf_sha256": sent["pdf_sha256"],
            "offer_sha256": sent["offer_sha256"], "attempt_id": sent["attempt_id"],
            "envelope_id": row["provider_envelope_id"], "envelope_completed_at": copy["envelope_completed_at"],
            "signers": [{**s, "signed_at": execution["signed_at"]} for s, execution in zip(signers, evidence)],
            "document_sha256": copy["document_sha256"], "certificate_sha256": copy["certificate_sha256"]}


def review_term(row, day):
    fact = row.get("accepted_boarding_term")
    if not isinstance(fact, dict) or row.get("provider_completion_evidence") != "signed_copy_verified":
        return None
    sent = (row.get("docusign_send") or {}).get("sent") or {}
    copy = row.get("signed_copy") or {}
    if copy.get("state") != "verified" or _fact_from_proof(row, sent, copy) != fact:
        return None
    term = {key: fact[key] for key in ("effective_from", "effective_through", "continuation")}
    status = "in_force"
    if day < term["effective_from"]:
        status = "scheduled"
    elif day > term["effective_through"]:
        status = "ended"
    return {**term, "request_id": fact["request_id"], "version_id": fact["version_id"], "status": status}
