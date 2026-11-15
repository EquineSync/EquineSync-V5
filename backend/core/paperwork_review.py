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
from typing import Any, Dict, List, Optional

from core.document_workflows import DOCUMENT_REQUESTS_COLLECTION, DOCUMENT_TEMPLATES_COLLECTION
from core.minor_safety import MINOR_STATUS_ADULT, MINOR_STATUS_UNKNOWN, normalize_minor_status

NOT_DECIDED = ("acceptance", "eligibility", "signature", "amendment", "waiver", "legal_interpretation")
PENDING = {"draft", "sent", "viewed"}
ENDED = {"declined", "voided", "expired"}


def _parse(value: Any) -> Optional[datetime]:
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def _request_source(row: Dict[str, Any]) -> Dict[str, Any]:
    return {"kind": "document_request", "id": row.get("id"), "template_id": row.get("template_id"),
            "status": row.get("local_status") or row.get("status"), "updated_at": row.get("updated_at"),
            "status_changed_at": row.get("provider_status_changed_at"), "expires_at": row.get("expires_at")}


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


def match(current: List[Dict[str, Any]], requests: List[Dict[str, Any]], versions: Dict[str, int],
          minor_status: str, now: datetime) -> Dict[str, Any]:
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
    completed = [r for r in requests if _status(r) == "completed"]
    on_current = [r for r in completed if r.get("template_id") in current_ids]
    if on_current:
        row = max(on_current, key=lambda r: str(r.get("provider_status_changed_at") or r.get("updated_at") or ""))
        if row.get("provider_completion_evidence") == "callback_only":
            # FF-30-R006: DocuSign said completed; no certificate or hash was checked.
            item["uncertain"].append("completion_evidence_callback_only")
        days = max((int(t.get("expires_after_days") or 0) for t in current), default=0)
        done_at = _parse(row.get("provider_status_changed_at") or row.get("updated_at"))
        expires = _parse(row.get("expires_at"))
        if expires and expires <= now:
            # A request's own expires_at is set by its creator with no stated
            # meaning (signing deadline or validity), so it cannot decide.
            item["uncertain"].append("request_expiry_date_passed_meaning_unsettled")
        if days:
            if done_at is None:
                item["uncertain"].append("completion_time_unknown_expiry_unsettled")
            elif done_at + timedelta(days=days) <= now:
                return {**item, "finding": "gap", "reason": "completed_request_older_than_template_term"}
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


# How an optional consent stands, in its own words (FF-30-R002), never "gap", which means something owed:
# given; awaiting (a request is still open); lapsed (it was given, but on a version or term that is no longer
# current); not_given (every request ended without it); unsettled (the records cannot decide).
OPTIONAL_STATES = {
    "request_awaiting_completion": "awaiting",
    "request_past_its_expiry_date": "awaiting",
    "completed_request_older_than_template_term": "lapsed",
    "completed_only_on_superseded_version": "lapsed",
    "request_not_completed": "not_given",
}


def _optional_item(item: Dict[str, Any], requests: List[Dict[str, Any]]) -> Dict[str, Any]:
    finding = item.pop("finding")
    if finding == "match":
        state = "given"
    elif finding == "unsettled":
        state = "unsettled"
    elif item.get("reason") in OPTIONAL_STATES:
        state = OPTIONAL_STATES[item["reason"]]
    else:
        # "no_request" here means every request was made on a template version that is no longer current.
        state = "awaiting" if any(_status(r) in PENDING for r in requests) else "not_given"
    return {**item, "consent": "optional", "state": state}


async def review(db, *, barn_id: str, subject_user_id: str, now: Optional[datetime] = None) -> Optional[Dict[str, Any]]:
    """None when the subject is not a current member of this barn."""
    from core.account_memberships import MEMBERSHIP_COLLECTION, principal_is_current

    now = now or datetime.now(timezone.utc)
    memberships = await db[MEMBERSHIP_COLLECTION].find(
        {"user_id": subject_user_id, "barn_id": barn_id, "membership_status": "active"}, {"_id": 0, "role": 1}).to_list(50)
    subject = await db.users.find_one({"id": subject_user_id}, {"_id": 0, "password_hash": 0})
    if not memberships or not principal_is_current(subject):
        return None
    roles = sorted({m.get("role") for m in memberships if m.get("role")})
    minor_status = normalize_minor_status((subject or {}).get("minor_status") or MINOR_STATUS_UNKNOWN)
    templates = await db[DOCUMENT_TEMPLATES_COLLECTION].find({"barn_id": barn_id}, {"_id": 0}).to_list(500)
    versions = {t.get("id"): int(t.get("version") or 1) for t in templates}
    current = _current_versions([t for t in templates if t.get("status") == "active"])
    required = {key: rows for key, rows in current.items()
                if any(set(roles) & set(t.get("required_for_roles") or []) for t in rows)}
    from core import optional_consents  # call time: harnesses stub core modules
    consents = optional_consents.enabled()
    # A minor's paperwork may name their student profile instead of their login.
    subjects = [{"subject_user_id": subject_user_id}]
    if (subject or {}).get("student_profile_id"):
        subjects.append({"subject_student_profile_id": subject["student_profile_id"]})
    # A guardian's own DocuSign copy (core/guardian_envelopes.py) counts only through its request.
    requests = await db[DOCUMENT_REQUESTS_COLLECTION].find(
        {"barn_id": barn_id, "$or": subjects, "guardian_envelope_of": {"$exists": False}}, {"_id": 0}).to_list(500)
    optional_items = []
    if consents:
        # FF-30-R002 (founder 3c-1): the code says which types are optional, never the stored row, which may still
        # list roles copied from the contract before the change. An optional type is listed apart, only where it was
        # asked of this person, never counted, and never called a gap: not giving it is a choice.
        for key in sorted(k for k in current if optional_consents.is_optional(k)):
            mine = [r for r in requests if r.get("document_type") == key]
            if mine:
                optional_items.append(_optional_item(match(current[key], mine, versions, minor_status, now), mine))
        required = {key: rows for key, rows in required.items() if not optional_consents.is_optional(key)}
    items = []
    for key in sorted(required):
        mine = [r for r in requests if r.get("document_type") == key]
        items.append(match(required[key], mine, versions, minor_status, now))
    uncertain = []
    if minor_status == MINOR_STATUS_UNKNOWN:
        uncertain.append("age_unknown")
    if not current:
        uncertain.append("no_active_templates_in_barn")
    result = {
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
    if consents:
        # Not in "summary": an optional consent is never a gap in what the role requires.
        result["optional_items"] = optional_items
    return result
