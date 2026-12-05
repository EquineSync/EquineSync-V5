"""Fixed terms offered in an adult owner's boarding envelope (FF-30-R008)."""
import hashlib
import json
import unicodedata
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


async def _current_owner_profile(db, barn_id, owner_id, profile_id):
    """The one issuing-barn profile whose typed account links agree on this owner."""
    from core.minor_communication import _STUDENT_USER_FIELDS
    from core.minor_safety import AGE_BASIS_FIELD

    if not isinstance(profile_id, str) or not profile_id or not owner_id:
        return None
    projection = {field: 1 for field in (*_STUDENT_USER_FIELDS, "minor_status", "birthdate", AGE_BASIS_FIELD)}
    profiles = await db.student_profiles.find({"barn_id": barn_id, "id": profile_id}, projection).to_list(2)
    if len(profiles) != 1:
        return None
    student = profiles[0]
    links = [student[field] for field in _STUDENT_USER_FIELDS if student.get(field) not in (None, "")]
    return student if links and all(link == owner_id for link in links) else None


async def bound_owner_profile(db, barn_id, owner_id, profile_id):
    if not await _current_owner_profile(db, barn_id, owner_id, profile_id):
        return None
    # A profile-only request has no explicit subject to disambiguate two
    # accounts that both refer to the same profile.
    accounts = await db.users.find({"student_profile_id": profile_id}, {"_id": 0, "id": 1}).to_list(2)
    return profile_id if accounts == [{"id": owner_id}] else None


async def eligible_guest_draft_owner(db, barn_id, form, template):
    from core.facility_maintenance import barn_principal
    from core.minor_communication import account_minor_status

    owner = form.get("subject_user_id")
    if (template or {}).get("document_type") != DOCUMENT_TYPE:
        return False
    principal = await barn_principal(db, barn_id, owner)
    if not principal or principal["role"] != "horse_owner":
        return False
    profile = form.get("subject_student_profile_id")
    if profile:
        from core.minor_safety import minor_status_for_student
        student = await _current_owner_profile(db, barn_id, owner, profile)
        if not student or minor_status_for_student(student) != "adult":
            return False
    return await account_minor_status(db, barn_id=barn_id, user_id=owner) == "adult"


def named_countersigner(row):
    """An adult boarding request stores its subject first, then its named manager."""
    ids = row.get("required_signer_user_ids") or []
    if len(ids) == 2 and ids[0] == row.get("subject_user_id"):
        return ids[1]
    return None


def offer_labels(subject_name, countersigner_name):
    # The provider uses an email address as its fallback label. The manager
    # confirmation uses the signer role when no public display name is available.
    return {key: value if isinstance(value, str) and value.strip() and "@" not in value else None
            for key, value in (("subject_name", subject_name), ("countersigner_name", countersigner_name))}


def _attempt_plan(attempt):
    contents = attempt.get("contents") or {}
    term, signers = contents.get("boarding_term"), contents.get("signers") or []
    if valid_term(term) and [s.get("role") for s in signers] == ["subject", "facility_countersigner"]:
        return term, signers[0].get("user_id"), signers[1].get("user_id"), contents.get("offer_labels") or {}
    return None


async def annotate_draft_offers(db, requests, listed, manager):
    drafts = [(row, projection) for row, projection in zip(requests, listed)
              if row.get("document_type") == DOCUMENT_TYPE and row.get("local_status") == "draft"
              and not row.get("provider_envelope_id") and valid_term(row.get("boarding_term"))]
    if not drafts:
        return
    from core.facility_maintenance import barn_principals
    from core.tenancy import resolve_barn_id

    plans = []
    ids = set()
    for row, projection in drafts:
        fresh = (row["boarding_term"], row["subject_user_id"], named_countersigner(row) or manager["id"], None)
        attempts = (row.get("docusign_send") or {}).get("uncertain") or []
        earlier = _attempt_plan(attempts[0]) if attempts else None
        if earlier and any(_attempt_plan(attempt) != earlier for attempt in attempts[1:]):
            earlier = None
        plans.append((projection, fresh, bool(attempts), earlier))
        ids.update(fresh[1:3])
        if earlier:
            ids.update(earlier[1:3])
    people = await barn_principals(db, resolve_barn_id(manager), list(ids))

    def describe(plan):
        term, owner, counter, frozen_labels = plan
        if frozen_labels is None:
            return {**term, **offer_labels(people.get(owner, {}).get("name"), people.get(counter, {}).get("name"))}
        return {**term, **offer_labels(frozen_labels.get("subject_name") if owner in people else None,
                                       frozen_labels.get("countersigner_name") if counter in people else None)}

    issuing = enabled()
    for projection, fresh, recovering, earlier in plans:
        if recovering:
            # Until lookup identifies the envelope, state only an earlier plan
            # shared by every possible attempt. Never expose attempt or user IDs.
            projection["boarding_offer"] = {**(describe(earlier) if earlier else {}),
                                            "recovery": True, "fresh_offer": describe(fresh) if issuing else None}
        else:
            projection["boarding_offer"] = describe(fresh)


def term_lines(term):
    return ("Fixed boarding term", f'Effective date: {term["effective_from"]}',
            f'End date: {term["effective_through"]} (inclusive)', "No continuation.")


def recipient_digest(recipient):
    # Use only the REST recipient fields we actually sent, including the
    # substituted sandbox address. Keep private identity data out of reads.
    name = recipient.get("name")
    email = recipient.get("email")
    if not isinstance(name, str) or not name.strip() or not isinstance(email, str) or not email.strip():
        return None
    return hashlib.sha256(json.dumps([name.strip(), email.strip()], ensure_ascii=False).encode()).hexdigest()


def _blank_signing_fields(page):
    import pymupdf

    blanks = []
    for marker in ("/es_sig_1/", "/es_date_1/", "/es_sig_2/", "/es_date_2/"):
        for anchor in page.search_for(marker):
            for above, below in ((14, 20), (2, 2)):
                box = pymupdf.Rect(anchor.x0, anchor.y0 - above, anchor.x0 + 150, anchor.y1 + below)
                rect = (box & page.rect).irect
                patch = page.get_pixmap(clip=rect)
                if patch.samples == b"\xff" * (patch.stride * patch.height):
                    blanks.append(list(rect))
                    break
    return blanks


def document_appearance(pdf, *, signature_fields=None, offered_wording=None):
    """Fingerprint the complete visible letter pages. At issue, locate the four
    reserved signing fields. Only blank paper beside the original anchors may
    receive signing ink. At completion always use the *frozen* rectangles.
    A changed layout, extra page or unreadable rendition cannot establish a term.
    """
    import pymupdf

    issuing = signature_fields is None
    fields = [] if issuing else signature_fields
    digest = hashlib.sha256()
    try:
        with pymupdf.open(stream=pdf, filetype="pdf") as document:
            if not 1 <= len(document) <= 300 or (not issuing and len(fields) != len(document)):
                return None
            words = []
            for i, page in enumerate(document):
                if page.rect != pymupdf.paper_rect("letter"):
                    return None
                if issuing:
                    words.extend(page.get_text().split())
                    fields.append(_blank_signing_fields(page))
                pixels = page.get_pixmap()
                for box in fields[i]:
                    pixels.set_rect(pymupdf.IRect(box), (255, 255, 255))
                digest.update(pixels.samples_mv)
            if issuing:
                if sum(len(boxes) for boxes in fields) != 4:
                    return None
                readable = unicodedata.normalize("NFKC", " ".join(words))
                if not offered_wording or unicodedata.normalize("NFKC", " ".join(offered_wording.split())) not in readable:
                    return None
    except (ValueError, TypeError, RuntimeError, OSError, pymupdf.mupdf.FzErrorBase):
        return None
    return {"pages_sha256": digest.hexdigest(), "signature_fields": fields}


def offer_digest(row, contents):
    # The request exists before its envelope ID does. The provider carries the
    # attempt ID, including on recovery. Its frozen PDF identifies the exact
    # document rendered for these signers under this version of the template.
    material = {"barn_id": row["barn_id"], "request_id": row["id"], "template_id": row["template_id"],
                **{key: contents[key] for key in ("boarding_term", "attempt_id", "text", "pdf_sha256",
                                                  "signers", "mode", "account_id", "execution_proof")}}
    if "offer_labels" in contents:
        material["offer_labels"] = contents["offer_labels"]
    return hashlib.sha256(json.dumps(material, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def recipients_match(row, envelope):
    """Bind the checked provider positions to the original envelope and attempt."""
    from core.docusign_envelopes import ATTEMPT_ID_FIELD

    sent = (row.get("docusign_send") or {}).get("sent") or {}
    fields = {f.get("name"): f.get("value") for f in (envelope.get("customFields") or {}).get("textCustomFields", [])}
    if (not sent.get("attempt_id") or fields.get(ATTEMPT_ID_FIELD) != sent["attempt_id"]
            or envelope.get("envelopeId") != row["provider_envelope_id"]):
        return False
    proof = sent.get("execution_proof") or {}
    recipients = sorted(envelope["recipients"]["signers"], key=lambda s: str(s.get("routingOrder")))
    if [(s.get("recipientId"), s.get("routingOrder")) for s in recipients] != [("1", "1"), ("2", "2")]:
        return False
    identities = [recipient_digest(s) for s in recipients]
    return None not in identities and len(set(identities)) == 2 and identities == proof.get("recipients")


def execution_matches(sent, document):
    """Compare the retained signed document with the original visible offer."""
    appearance = (sent.get("execution_proof") or {}).get("appearance")
    if not appearance or not isinstance(appearance.get("signature_fields"), list):
        return False
    return document_appearance(document, signature_fields=appearance["signature_fields"]) == appearance


def fact_from_proof(row, sent, copy):
    term = sent.get("boarding_term")
    if (not sent.get("execution_proof") or not valid_term(term) or row.get("document_type") != DOCUMENT_TYPE
            or row.get("guardian_envelope_of")):
        return None
    signers = sent.get("signers") or []
    if ([s.get("role") for s in signers] != ["subject", "facility_countersigner"]
            or not all(s.get("user_id") for s in signers) or signers[0]["user_id"] != row.get("subject_user_id")
            or [s.get("routing_order") for s in signers] != [1, 2]):
        return None
    evidence = copy.get("signers") or []
    if (sent.get("mode") != copy.get("mode") or [s.get("routing_order") for s in evidence] != [1, 2]
            or not all(s.get("signed_at") for s in evidence)
            or not all(copy.get(k) for k in ("envelope_completed_at", "document_sha256", "certificate_sha256"))):
        return None
    text = sent.get("text") or {}
    if (text.get("template_id") != row["template_id"] or not text.get("version_id") or not text.get("sha256")
            or not sent.get("attempt_id") or not sent.get("pdf_sha256") or not sent.get("mode") or not sent.get("account_id")
            or sent.get("offer_sha256") != offer_digest(row, sent)):
        return None
    return {**term, "barn_id": row["barn_id"], "request_id": row["id"], "template_id": text["template_id"],
            "version_id": text["version_id"], "text_sha256": text["sha256"], "pdf_sha256": sent["pdf_sha256"],
            "offer_sha256": sent["offer_sha256"], "mode": sent["mode"], "attempt_id": sent["attempt_id"],
            "envelope_id": row["provider_envelope_id"], "envelope_completed_at": copy["envelope_completed_at"],
            "signers": [{**s, "signed_at": execution["signed_at"]} for s, execution in zip(signers, evidence)],
            "document_sha256": copy["document_sha256"], "certificate_sha256": copy["certificate_sha256"]}


def review_term(row, day):
    fact = row.get("accepted_boarding_term")
    if not isinstance(fact, dict) or row.get("provider_completion_evidence") != "signed_copy_verified":
        return None
    sent = (row.get("docusign_send") or {}).get("sent") or {}
    copy = row.get("signed_copy") or {}
    if copy.get("state") != "verified" or fact_from_proof(row, sent, copy) != fact:
        return None
    term = {key: fact[key] for key in ("effective_from", "effective_through", "continuation")}
    status = "in_force"
    if day < term["effective_from"]:
        status = "scheduled"
    elif day > term["effective_through"]:
        status = "ended"
    return {**term, "request_id": fact["request_id"], "version_id": fact["version_id"], "status": status}
