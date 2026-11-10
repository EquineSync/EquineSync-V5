"""core/minor_block_notice.py — FD-2026-09-20-27: when the platform refuses a
message on minor-safety grounds, the sender is told why and what resolves it.

The refusal itself does not change (the gates stay fail-closed, F-19-5 kept as
designed). What changes is that the 403 carries a plain-language notice and
the same notice is written to the sender's in-app inbox, so the person who
hit the block can act on it, or knows who can.

Disclosure rule: staff who manage students (they can already open the
student's profile) are told which student needs attention, by display name.
Anyone else is told what kind of thing is wrong and who fixes it. No notice
ever carries a birthdate, a relationship state word (pending, revoked,
disputed), the message body, or the subject.
"""
from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Any, Dict, Iterable, List, Optional

from core.minor_safety import MINOR_STATUS_UNKNOWN, minor_status_for_student

NOTICE_EVENT_TYPE = "message.blocked"
NOTICE_CATEGORY = "safeguarding"
STAFF_ROLES = frozenset({"admin", "barn_owner", "barn_manager", "trainer"})
RESOLVE_BARN_ADMIN = "barn_admin"
RESOLVE_SENDER = "sender"

# Public reason keys: what the sender is told, never the gate's internal code.
UNKNOWN_AGE = "unknown_age"
GUARDIAN_NOT_INCLUDED = "guardian_not_included"
GUARDIAN_MISSING = "guardian_missing"
GUARDIAN_LINK_NEEDS_ATTENTION = "guardian_link_needs_attention"
STUDENT_NOT_FOUND = "student_not_found"
GUARDIAN_SETUP_REQUIRED = "guardian_setup_required"

_REASON_MAP = {
    "MINOR_STATUS_UNKNOWN": UNKNOWN_AGE,
    "active_guardian_required": GUARDIAN_NOT_INCLUDED,
    "last_guardian_removal_blocked": GUARDIAN_NOT_INCLUDED,
    "GUARDIAN_REQUIRED": GUARDIAN_MISSING,
    "PER_MINOR_GUARDIAN_COVERAGE_INCOMPLETE": GUARDIAN_MISSING,
    "GUARDIAN_LINK_PENDING": GUARDIAN_LINK_NEEDS_ATTENTION,
    "GUARDIAN_LINK_REVOKED": GUARDIAN_LINK_NEEDS_ATTENTION,
    "GUARDIAN_LINK_EXPIRED": GUARDIAN_LINK_NEEDS_ATTENTION,
    "GUARDIAN_LINK_DISPUTED": GUARDIAN_LINK_NEEDS_ATTENTION,
    "GUARDIAN_LINK_SUSPENDED": GUARDIAN_LINK_NEEDS_ATTENTION,
    "GUARDIAN_CROSS_BARN": GUARDIAN_LINK_NEEDS_ATTENTION,
    "GUARDIAN_AUTHORITY_SCOPE_MISSING": GUARDIAN_LINK_NEEDS_ATTENTION,
    "GUARDIAN_AUTHORITY_RESTRICTED": GUARDIAN_LINK_NEEDS_ATTENTION,
    "student_profile_not_found": STUDENT_NOT_FOUND,
}

_TEXT: Dict[str, Dict[str, str]] = {
    UNKNOWN_AGE: {
        "title": "Message not sent: a student's age is not on file",
        "why": ("A student linked to a recipient of this message has no birthdate on file. EquineSync cannot "
                "tell whether they are a minor, so it refuses every message that could reach them until the "
                "age is known. This also covers messages about that guardian's other students."),
        "staff": ("Open the student's profile and enter the birthdate. The block lifts as soon as it is saved; "
                  "then send the message again."),
        "other": "Ask the Barn Admin to add the student's birthdate to their profile, then send the message again.",
        "role": RESOLVE_BARN_ADMIN,
    },
    GUARDIAN_NOT_INCLUDED: {
        "title": "Message not sent: the guardian must be included",
        "why": "This message concerns a minor. A message about a minor must include the minor's active guardian.",
        "staff": "Add the guardian as a participant and send the message again.",
        "other": "Add the guardian as a participant and send the message again.",
        "role": RESOLVE_SENDER,
    },
    GUARDIAN_MISSING: {
        "title": "Message not sent: the student has no active guardian",
        "why": ("This message concerns a minor whose profile has no active guardian. EquineSync does not allow "
                "electronic contact about a minor until a guardian is linked."),
        "staff": ("Open the student's profile and link a guardian, or accept the guardian's pending invite; "
                  "then send the message again."),
        "other": "Ask the Barn Admin to link the student's guardian, then send the message again.",
        "role": RESOLVE_BARN_ADMIN,
    },
    GUARDIAN_LINK_NEEDS_ATTENTION: {
        "title": "Message not sent: a guardian link needs attention",
        "why": ("A guardian link on a student's profile is not in a state that allows electronic contact about "
                "that student."),
        "staff": ("Open the student's profile, Guardians section, and resolve the link that is flagged; "
                  "then send the message again."),
        "other": "Ask the Barn Admin to review the student's guardian link, then send the message again.",
        "role": RESOLVE_BARN_ADMIN,
    },
    STUDENT_NOT_FOUND: {
        "title": "Message not sent: the student could not be found",
        "why": "The student named on this message does not exist in this barn.",
        "staff": "Check the student reference on the message and send it again.",
        "other": "Check the student reference on the message and send it again.",
        "role": RESOLVE_SENDER,
    },
    GUARDIAN_SETUP_REQUIRED: {
        "title": "Message not sent: guardian setup is required",
        "why": "This message concerns a minor whose guardian setup is incomplete.",
        "staff": "Open the student's profile and complete the guardian setup; then send the message again.",
        "other": "Ask the Barn Admin to complete the student's guardian setup, then send the message again.",
        "role": RESOLVE_BARN_ADMIN,
    },
}


def public_reason(internal_reason: Optional[str]) -> str:
    return _REASON_MAP.get(str(internal_reason or ""), GUARDIAN_SETUP_REQUIRED)


def _is_staff(user: Dict[str, Any]) -> bool:
    return (user.get("role") or "").strip().lower() in STAFF_ROLES


def _display_name(profile: Dict[str, Any]) -> str:
    return str(profile.get("display_name") or profile.get("full_name") or "Student (no name on file)")


async def _students_needing_attention(db: Any, *, barn_id: str, reason: str,
                                      student_profile_ids: Iterable[Any]) -> List[Dict[str, str]]:
    """Which of the involved students the notice should name (staff only).
    For an unknown-age block, only the students whose age is unknown."""
    out: List[Dict[str, str]] = []
    coll = getattr(db, "student_profiles", None)
    if coll is None:
        return out
    for sid in [str(s) for s in (student_profile_ids or []) if s]:
        profile = await coll.find_one({"id": sid, "barn_id": barn_id}, {"_id": 0})
        if not profile:
            continue
        if reason == UNKNOWN_AGE and minor_status_for_student(profile) != MINOR_STATUS_UNKNOWN:
            continue
        out.append({"id": sid, "display_name": _display_name(profile)})
    return out


async def build_notice(db: Any, *, actor_user: Dict[str, Any], internal_reason: Optional[str],
                       student_profile_ids: Iterable[Any] = ()) -> Dict[str, Any]:
    reason = public_reason(internal_reason)
    text = _TEXT[reason]
    staff = _is_staff(actor_user)
    notice: Dict[str, Any] = {
        "code": "minor_safety_block",
        "policy": "FD-2026-09-20-27",
        "reason": reason,
        "title": text["title"],
        "why": text["why"],
        "how_to_resolve": text["staff"] if staff else text["other"],
        "resolve_role": text["role"],
    }
    if staff:
        barn_id = str(actor_user.get("barn_id") or "primary")
        notice["students"] = await _students_needing_attention(
            db, barn_id=barn_id, reason=reason, student_profile_ids=student_profile_ids)
    return notice


async def notify_sender(db: Any, *, actor_user: Dict[str, Any], internal_reason: Optional[str],
                        student_profile_ids: Iterable[Any] = ()) -> Dict[str, Any]:
    """Build the notice, write it to the sender's in-app inbox, return it for
    the 403 detail. The inbox row has the same shape as a task-event
    notification so the bell renders it unchanged."""
    notice = await build_notice(db, actor_user=actor_user, internal_reason=internal_reason,
                                student_profile_ids=student_profile_ids)
    now = datetime.now(timezone.utc).isoformat()
    names = ", ".join(s["display_name"] for s in notice.get("students") or [])
    summary = notice["title"] + ". " + notice["how_to_resolve"] + (f" Student: {names}." if names else "")
    row = {
        "id": str(uuid.uuid4()),
        "user_id": str(actor_user.get("id") or ""),
        "event_id": str(uuid.uuid4()),
        "event_type": NOTICE_EVENT_TYPE,
        "category": NOTICE_CATEGORY,
        "title": notice["title"],
        "summary": summary,
        "block_reason": notice["reason"],
        "task_id": None,
        "subject_horse_ids": [],
        "occurred_at": now,
        "read_at": None,
        "created_at": now,
    }
    if getattr(db, "notifications", None) is not None and row["user_id"]:
        from core import in_app_notices  # C47: the one in-app notice writer (call time)
        written = await in_app_notices.insert_one(db, dict(row))
        if in_app_notices.outcome(written) is None:   # the sender's own row exists (not held or rerouted, C47)
            notice["notice_id"] = row["id"]
    return notice
