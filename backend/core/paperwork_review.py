"""Paperwork matches and gaps for one member: a review aid (FF-30-R012).

For a member of the caller's barn, list the paperwork their role requires
under the barn's active document templates, and match each requirement to the
member's document requests (by login or by student profile). Every finding
cites the template versions and the requests it was read from. A requirement
is a match, a gap, or unsettled when the records cannot decide; anything else
the records cannot settle is listed as uncertain rather than guessed.

This decides nothing. It does not accept a document, certify eligibility,
sign, amend, waive or interpret an agreement, and it writes nothing: any
follow-up is a person's choice through the existing document request flow.
"""
from datetime import datetime, timedelta, timezone
from typing import Any, Collection, Dict, List, Optional

from core import boarding_agreement_terms, emergency_vet_form
from core.document_workflows import (
    ACKNOWLEDGEMENT_DOCUMENT_TYPES, DOCUMENT_REQUESTS_COLLECTION, DOCUMENT_TEMPLATES_COLLECTION,
)
from core.minor_safety import MINOR_STATUS_ADULT, MINOR_STATUS_UNKNOWN, normalize_minor_status
from core.paperwork_renewal import DEFAULT_DAYS, saved_days

NOT_DECIDED = ("acceptance", "eligibility", "signature", "amendment", "waiver", "legal_interpretation")
PENDING = {"draft", "sent", "viewed"}
ENDED = {"declined", "voided", "expired"}
ROLE_REQUIRED_AGREEMENTS = {
    "lesson_program_agreement",
    "boarding_facility_services_agreement",
    "trainer_service_provider_agreement",
}
BARN_RENEWAL_TYPES = {
    "general_liability_waiver",
    "minor_participant_liability_waiver",
    *ACKNOWLEDGEMENT_DOCUMENT_TYPES,
}


def _parse(value: Any) -> Optional[datetime]:
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


# FF-30-R009: a guardian request staff must look at, whatever its state (core/guardian_envelopes.STAFF_FLAG, or the
# guardian_attention that ended it). Staff only: a guardian's own page never shows either (the independent review of
# round 6 on #2117, finding 3).
GUARDIAN_STAFF_CODES = {
    "signature_not_counted": "guardian_signature_not_counted",
    "signed_without_current_guardian_link": "guardian_signature_not_counted",
    "void_abandoned": "guardian_copy_not_voided",
    "signed_copy_not_verified": "guardian_signed_copy_not_verified",
    "no_copy_open": "guardian_copy_none_open",
}
GUARDIAN_STAFF_MESSAGES = {
    "guardian_signature_not_counted": "A guardian signed, but the signature can’t count. Staff decide what happens next.",
    "guardian_copy_not_voided": "A guardian’s copy couldn’t be cancelled at DocuSign. Void it there.",
    "guardian_signed_copy_not_verified": "A guardian’s signed copy couldn’t be verified.",
    "guardian_copy_none_open": "No guardian’s copy of this request is open, and none counted. Send it again once a "
                               "guardian can be sent one.",
    "guardian_copy_needs_staff": "A guardian’s copy needs staff attention.",
}


def _guardian_staff(item: Dict[str, Any], requests: List[Dict[str, Any]]) -> None:
    from core.guardian_envelopes import STAFF_FLAG  # call time
    for row in requests:
        flagged = row.get(STAFF_FLAG)
        for reason in [*(flagged if isinstance(flagged, list) else [flagged]), row.get("guardian_attention")]:
            code = GUARDIAN_STAFF_CODES.get(str(reason), "guardian_copy_needs_staff") if reason else None
            if code and code not in item["uncertain"]:
                item["uncertain"].append(code)
                item.setdefault("uncertainty_messages", {})[code] = GUARDIAN_STAFF_MESSAGES[code]


def _request_source(row: Dict[str, Any]) -> Dict[str, Any]:
    changed = row.get("provider_status_changed_at")
    if row.get("document_type") == boarding_agreement_terms.DOCUMENT_TYPE and row.get("boarding_term"):
        from core.signature_webhook_gate import current_observation_time
        changed = current_observation_time(row)
    return {"kind": "document_request", "id": row.get("id"), "template_id": row.get("template_id"),
            "status": row.get("local_status") or row.get("status"), "updated_at": row.get("updated_at"),
            "status_changed_at": changed, "expires_at": row.get("expires_at")}


def _current_versions(templates: List[Dict[str, Any]]) -> Dict[str, List[Dict[str, Any]]]:
    """All active rows at the highest active version of each document type.

    Templates are created, never updated, and nothing makes a version unique,
    so several active rows can share the current version.
    """
    rows: Dict[str, List[Dict[str, Any]]] = {}
    for row in templates:
        key = row.get("document_type")
        if not key:
            continue
        held = rows.get(key) or []
        version, top = int(row.get("version") or 1), int((held[0] if held else {}).get("version") or 0)
        if version > top:
            rows[key] = [row]
        elif version == top:
            held.append(row)
    return rows


def _status(row: Dict[str, Any]) -> str:
    return row.get("local_status") or row.get("status") or ""


def _boarding_periods(item, completed, current_ids, now):
    """Keep the evidence on each request. Only current-template completions
    can satisfy the requirement. Independent requests have no succession order.
    """
    sources = {s["id"]: s for s in item["sources"] if s["kind"] == "document_request"}
    periods = []
    missing = False
    for row in completed:
        source = sources[row["id"]]
        evidence = row.get("provider_completion_evidence")
        if evidence in {"callback_only", "provider_lookup_only", "signed_copy_verified"}:
            source["provider_completion_evidence"] = evidence
        term = boarding_agreement_terms.review_term(row, now.date().isoformat())
        if evidence == "signed_copy_verified" and not source["status_changed_at"] and row.get("boarding_term"):
            copy = row.get("signed_copy") or {}
            # Earlier copies can also be bound through the validated accepted fact.
            same_envelope = row.get("provider_envelope_id") and copy.get("envelope_id") == row["provider_envelope_id"]
            if copy.get("state") == "verified" and (same_envelope or ("envelope_id" not in copy and term)):
                source["status_changed_at"] = copy.get("envelope_completed_at")
        qualifications = []
        if term:
            source["agreement_term"] = term
            if (row.get("signed_copy") or {}).get("mode") == "sandbox":
                source["signed_copy_test"] = True
        else:
            qualifications.append("agreement_term_not_recorded")
        if evidence == "callback_only":
            qualifications.append("completion_evidence_callback_only")
        elif evidence == "provider_lookup_only":
            qualifications.append("completion_evidence_provider_lookup_only")
        expires = _parse(row.get("expires_at"))
        if expires and expires <= now:
            qualifications.append("request_expiry_date_passed_meaning_unsettled")
        if qualifications:
            source["uncertain"] = qualifications
        if row.get("template_id") in current_ids:
            if term:
                periods.append(term)
            else:
                missing = True
            item["uncertain"].extend(q for q in qualifications if q not in item["uncertain"])
    if missing:
        item.setdefault("uncertainty_messages", {})["agreement_term_not_recorded"] = "Term not recorded."
    if "completion_evidence_provider_lookup_only" in item["uncertain"]:
        item.setdefault("uncertainty_messages", {})["completion_evidence_provider_lookup_only"] = (
            "Provider lookup reports completion. Signed-copy verification is unconfirmed.")
    covering = [term for term in periods if term["status"] == "in_force"]
    if len(covering) > 1:
        return {**item, "finding": "unsettled", "reason": "overlapping_boarding_terms"}
    if covering:
        return {**item, "agreement_term": covering[0], "finding": "match", "reason": "completed_on_current_version"}
    if missing:
        if not any(r.get("boarding_term") or r.get("accepted_boarding_term") for r in completed
                   if r.get("template_id") in current_ids):
            return {**item, "finding": "match", "reason": "completed_on_current_version"}
        return {**item, "finding": "unsettled", "reason": "agreement_term_not_recorded"}
    if not periods:
        return None  # existing template-version rules decide
    if len(periods) == 1:
        term = periods[0]
        reason = "agreement_term_ended" if term["status"] == "ended" else "agreement_term_not_started"
        return {**item, "agreement_term": term, "finding": "gap", "reason": reason}
    return {**item, "finding": "gap", "reason": "no_boarding_term_in_force"}


def _in_force(row: Dict[str, Any], now: datetime, waiting: Collection[str] = ()) -> bool:
    """FF-30-R009: a signed amendment's request counts only from the day it takes effect; until then the agreement it
    amends stands (lead, #1998). Signed by now, it takes effect on its proposed day whenever that is later than today,
    so that day decides. Amendment days are UTC days (core/agreement_lifecycle._today), so the UTC day is compared
    even when the review runs on the barn's clock. One among ``waiting`` is signed and not in effect, its signed copy
    not verified (FF-30-R006, core/agreement_amendments.not_in_effect): it doesn't count on any day."""
    if row.get("id") in waiting:
        return False
    starts = str((row.get("amendment") or {}).get("effective_from") or "")[:10]
    return not starts or starts <= now.astimezone(timezone.utc).date().isoformat()


def match(current: List[Dict[str, Any]], requests: List[Dict[str, Any]], versions: Dict[str, int],
          minor_status: str, now: datetime, *, barn_renewal_days: Optional[int] = None,
          waiting: Collection[str] = ()) -> Dict[str, Any]:
    """A match, a gap, or unsettled when the records cannot decide."""
    shown = max(current, key=lambda t: str(t.get("created_at") or ""))
    version = int(shown.get("version") or 1)
    current_ids = {t.get("id") for t in current}
    item = {"document_type": shown.get("document_type"), "display_name": shown.get("display_name"),
            "template": {"id": shown.get("id"), "version": version}, "uncertain": [],
            "sources": [{"kind": "document_template", "id": t.get("id"), "version": int(t.get("version") or 1)}
                        for t in current] + [_request_source(r) for r in requests]}
    if len(current) > 1:
        item["uncertain"].append("several_active_templates_at_current_version")
    if any(t.get("requires_guardian_signature") for t in current) and minor_status == MINOR_STATUS_UNKNOWN:
        item["uncertain"].append("age_unknown_guardian_requirement_unsettled")
    statuses = [_status(r) for r in requests]
    if any(s not in PENDING | ENDED | {"completed"} for s in statuses) or any(
            r.get("provider_attention") is True and _status(r) in PENDING for r in requests):
        item["uncertain"].append("request_status_needs_attention")
    _guardian_staff(item, requests)
    completed = [r for r in requests if _status(r) == "completed" and _in_force(r, now, waiting)]
    on_current = [r for r in completed if r.get("template_id") in current_ids]
    if item["document_type"] == boarding_agreement_terms.DOCUMENT_TYPE and any(
            r.get("boarding_term") or r.get("accepted_boarding_term") for r in completed):
        period = _boarding_periods(item, completed, current_ids, now)
        if period:
            return period
    if on_current:
        row = max(on_current, key=lambda r: str(r.get("provider_status_changed_at") or r.get("updated_at") or ""))
        if row.get("provider_completion_evidence") == "callback_only":
            # FF-30-R006: DocuSign said completed; no certificate or hash was checked.
            item["uncertain"].append("completion_evidence_callback_only")
        expires = _parse(row.get("expires_at"))
        if expires and expires <= now:
            # A request's own expires_at is set by its creator with no stated
            # meaning (signing deadline or validity), so it cannot decide.
            item["uncertain"].append("request_expiry_date_passed_meaning_unsettled")
        if item["document_type"] in ROLE_REQUIRED_AGREEMENTS:
            item["uncertain"].append("agreement_term_not_recorded")
            item.setdefault("uncertainty_messages", {})["agreement_term_not_recorded"] = "Term not recorded."
        else:
            days = max((int(t.get("expires_after_days") or 0) for t in current), default=0)
            expiry_reason = "completed_request_older_than_template_term"
            if item["document_type"] in BARN_RENEWAL_TYPES:
                if barn_renewal_days:
                    days = barn_renewal_days
                    expiry_reason = "completed_request_older_than_barn_renewal_interval"
                elif days <= 0:
                    days = DEFAULT_DAYS
                    expiry_reason = "completed_request_older_than_yearly_default"
            if days:
                done_at = _parse(row.get("provider_status_changed_at") or row.get("updated_at"))
                if done_at is None:
                    item["uncertain"].append("completion_time_unknown_expiry_unsettled")
                elif (now - done_at).days >= days:
                    return {**item, "finding": "gap", "reason": expiry_reason}
        return {**item, "finding": "match", "reason": "completed_on_current_version"}
    if completed:
        known = [versions.get(r.get("template_id")) for r in completed]
        if any(v is None for v in known):
            return {**item, "finding": "unsettled", "reason": "completed_on_template_of_unknown_version"}
        if any(v >= version for v in known):
            return {**item, "finding": "unsettled", "reason": "completed_on_another_template_at_or_above_current_version"}
        return {**item, "finding": "gap", "reason": "completed_only_on_superseded_version",
                "superseded_versions": sorted(set(known))}
    pending = [r for r in requests if r.get("template_id") in current_ids and _status(r) in PENDING]
    if pending:
        if all((_parse(r.get("expires_at")) or now + timedelta(days=1)) <= now for r in pending):
            return {**item, "finding": "gap", "reason": "request_past_its_expiry_date"}
        return {**item, "finding": "gap", "reason": "request_awaiting_completion"}
    if any(r.get("template_id") in current_ids for r in requests):
        return {**item, "finding": "gap", "reason": "request_not_completed"}
    return {**item, "finding": "gap", "reason": "no_request"}


RANK = {"gap": 0, "unsettled": 1, "match": 2}


def match_by_horse(current: List[Dict[str, Any]], requests: List[Dict[str, Any]], versions: Dict[str, int],
                   minor_status: str, now: datetime, horses: List[Dict[str, Any]], *,
                   barn_renewal_days: Optional[int] = None, waiting: Collection[str] = ()) -> Dict[str, Any]:
    """#1588: the emergency veterinary care authorization covers one horse in one ownership period
    (core/emergency_vet_form). Each horse the member owns here is matched on its own forms by the same rules as any
    requirement; the item takes the first horse's finding that is furthest from a match, and cites every request.
    ``horses`` is never empty: a member who owns no current horse here has no item for this form (``review``)."""
    from core import emergency_vet_form as form
    cited = match(current, requests, versions, minor_status, now, barn_renewal_days=barn_renewal_days, waiting=waiting)
    item = {k: v for k, v in cited.items()
            if k not in ("finding", "reason", "uncertain", "uncertainty_messages", "superseded_versions")}
    done = [r for r in requests if _status(r) == "completed"]
    per = []
    for horse in horses:
        found = match(current, [r for r in requests if form.counts_for(r, horse)], versions, minor_status, now,
                      barn_renewal_days=barn_renewal_days, waiting=waiting)
        reason = found["reason"]
        if found["finding"] == "gap" and reason == "no_request":
            reason = form.why_none_counts(done, horse) or reason
        per.append({"horse_id": horse.get("id"), "horse_name": horse.get("name"), "finding": found["finding"],
                    "reason": reason, "uncertain": found["uncertain"],
                    **{k: found[k] for k in ("uncertainty_messages", "superseded_versions") if k in found}})
    worst = min(per, key=lambda h: RANK.get(h["finding"], 0))
    uncertain, messages = [], {}
    for entry in per:
        uncertain.extend(code for code in entry["uncertain"] if code not in uncertain)
        messages.update(entry.get("uncertainty_messages") or {})
    return {**item, "finding": worst["finding"], "reason": worst["reason"], "uncertain": uncertain,
            **({"uncertainty_messages": messages} if messages else {}),
            **({"superseded_versions": worst["superseded_versions"]} if "superseded_versions" in worst else {}),
            "horses": per}


def boarding_request_matches_subject(row, *, subject_user_id, bound_student_profile_id):
    named = row.get("subject_user_id")
    if named not in (None, ""):
        return named == subject_user_id
    return bool(bound_student_profile_id and row.get("subject_student_profile_id") == bound_student_profile_id)


async def review(db, *, barn_id: str, subject_user_id: str, now: Optional[datetime] = None,
                 reader: Optional[Dict[str, Any]] = None) -> Optional[Dict[str, Any]]:
    """None when the subject is not a current member of this barn. A ``reader`` who is a guardian on a request, or of
    its student, never reads its guardian staff flags (core/guardian_envelopes.without_staff_flags)."""
    from core.account_memberships import MEMBERSHIP_COLLECTION, principal_is_current
    from core.tenancy import resolve_barn_id

    now = now or datetime.now(timezone.utc)
    memberships = await db[MEMBERSHIP_COLLECTION].find(
        {"user_id": subject_user_id, "barn_id": barn_id, "membership_status": "active"}, {"_id": 0, "role": 1}).to_list(50)
    subject = await db.users.find_one({"id": subject_user_id}, {"_id": 0, "password_hash": 0})
    if not principal_is_current(subject):
        return None
    roles = sorted({m.get("role") for m in memberships if m.get("role")})
    # The owner role for boarding is the same current facility role used by Send.
    # A direct membership can still describe a previous role.
    boarding_type = boarding_agreement_terms.DOCUMENT_TYPE
    from core import barn_members
    owner_here = await barn_members.members(db, barn_id, ["horse_owner"], only=[subject_user_id])
    if not memberships and (not owner_here or resolve_barn_id(subject) == barn_id):
        return None
    boarding_roles = sorted((set(roles) - {"horse_owner"}) | set(owner_here.values()))
    minor_status = normalize_minor_status((subject or {}).get("minor_status") or MINOR_STATUS_UNKNOWN)
    review_scope = {"barn_id": barn_id}
    if not memberships:
        review_scope["document_type"] = boarding_type
    templates = await db[DOCUMENT_TEMPLATES_COLLECTION].find(review_scope, {"_id": 0}).to_list(500)
    if len(templates) == 500:
        templates = [t for t in templates if t.get("document_type") != boarding_type]
        templates.extend(await db[DOCUMENT_TEMPLATES_COLLECTION].find(
            {"barn_id": barn_id, "document_type": boarding_type}, {"_id": 0}).to_list(None))
    versions = {t.get("id"): int(t.get("version") or 1) for t in templates}
    current = _current_versions([t for t in templates if t.get("status") == "active"])
    required = {key: rows for key, rows in current.items()
                if any(set(boarding_roles if key == boarding_type else roles) & set(t.get("required_for_roles") or []) for t in rows)}
    renewal_days = await saved_days(db, barn_id) if BARN_RENEWAL_TYPES.intersection(required) else None
    # A minor's paperwork may name their student profile instead of their login.
    subjects = [{"subject_user_id": subject_user_id}]
    bound_profile = None
    profile_id = (subject or {}).get("student_profile_id")
    if profile_id:
        subjects.append({"subject_student_profile_id": profile_id, "document_type": {"$ne": boarding_type}})
        if boarding_type in required:
            bound_profile = await boarding_agreement_terms.bound_owner_profile(db, barn_id, subject_user_id, profile_id)
            if bound_profile:
                subjects.append({"document_type": boarding_type, "subject_user_id": {"$in": [None, ""]},
                                 "subject_student_profile_id": bound_profile})
    # A guardian's own DocuSign copy (core/guardian_envelopes.py) counts only through its request.
    scope = {**review_scope, "$or": subjects, "guardian_envelope_of": {"$exists": False}}
    requests = await db[DOCUMENT_REQUESTS_COLLECTION].find(scope, {"_id": 0}).to_list(500)
    from core import agreement_amendments, guardian_envelopes  # call time
    guarded = await guardian_envelopes.students_guarded_by(db, reader) if reader else set()

    def as_read(rows):
        return [guardian_envelopes.without_staff_flags(r, r, reader, guarded) for r in rows] if reader else rows
    requests = as_read(requests)
    items = []
    for key in sorted(required):
        mine = [r for r in requests if r.get("document_type") == key]
        clock = now
        if key == boarding_agreement_terms.DOCUMENT_TYPE:
            from core.barn_clock import barn_zone
            clock = now.astimezone(await barn_zone(db, barn_id))
            if len(requests) == 500:
                mine = as_read(await db[DOCUMENT_REQUESTS_COLLECTION].find(
                    {**scope, "document_type": key}, {"_id": 0}).to_list(None))
            mine = [r for r in mine if boarding_request_matches_subject(
                r, subject_user_id=subject_user_id, bound_student_profile_id=bound_profile)]
        waiting = await agreement_amendments.not_in_effect(db, mine)
        if key == emergency_vet_form.DOCUMENT_TYPE:
            horses = await emergency_vet_form.owned_horses(db, barn_id=barn_id, user_id=subject_user_id)
            if not horses:
                continue   # nothing for the form to authorize, and the create route refuses one: no item
            items.append(match_by_horse(required[key], mine, versions, minor_status, clock, horses,
                                        barn_renewal_days=renewal_days, waiting=waiting))
            continue
        items.append(match(required[key], mine, versions, minor_status, clock, barn_renewal_days=renewal_days,
                           waiting=waiting))
    uncertain = []
    if minor_status == MINOR_STATUS_UNKNOWN:
        uncertain.append("age_unknown")
    if not current:
        uncertain.append("no_active_templates_in_barn")
    return {
        "subject_user_id": subject_user_id, "barn_id": barn_id, "as_of": now.isoformat(),
        "subject_roles": roles, "subject_age_known": minor_status != MINOR_STATUS_UNKNOWN,
        "subject_is_adult": minor_status == MINOR_STATUS_ADULT,
        "review_aid": True, "binding": False, "effects": [], "not_decided": list(NOT_DECIDED),
        "uncertain": uncertain,
        "summary": {"required": len(items), "matched": sum(i["finding"] == "match" for i in items),
                    "gaps": sum(i["finding"] == "gap" for i in items),
                    "unsettled": sum(i["finding"] == "unsettled" for i in items),
                    "with_uncertainty": sum(bool(i["uncertain"]) for i in items)},
        "items": items,
    }
