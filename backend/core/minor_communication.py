"""Build-Next-5C minor communication guard.

Pure policy helpers plus one tiny DB-backed evaluator for the existing
`POST /api/messages` write path. This does not create a new messaging system,
thread model, notification channel, or frontend surface.
"""
from __future__ import annotations

import html
import logging
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any, Dict, Iterable, List, Optional, Tuple

import email_look
from core import audit
from core.account_memberships import without_terminated_principals
# The gate's order of ages (unknown, under 13, 13 to 17, adult; guardian_minor_workflow_gate blocks an unknown age).
from core.minor_safety import _MINOR_STATUS_RANK as _GATE_ORDER
from core.minor_safety import (
    AGE_BASIS_FIELD,
    AUTHORITY_SCOPE_COMMUNICATION,
    DECISION_ALLOW,
    DECISION_BLOCK,
    DECISION_REQUIRE_GUARDIAN,
    GUARDIAN_LINK_ACTIVE,
    GUARDIAN_LINK_COLLECTION,
    MINOR_STATUS_ADULT,
    MINOR_STATUS_MINOR_13_TO_17,
    MINOR_STATUS_UNDER_13,
    MINOR_STATUS_UNKNOWN,
    STUDENT_PROFILE_COLLECTION,
    WORKFLOW_MESSAGING,
    guardian_minor_workflow_gate,
    guardians_standing_for_student,
    guardians_who_stand,
    load_guardian_minor_authority_rows,
    load_guardian_rows_for_student,
    load_verified_guardian_linked_students,
    minor_status_for_student,
    normalize_minor_status,
    requires_guardian,
)

logger = logging.getLogger(__name__)

# FD-2026-09-09-16 (founder decision, 9 Sep 2026): guardian-only under 13,
# guardian-copy for 13 to 17; direct minor messaging is not approved for
# launch. Applied to every recipient list after the BN5-C and V1.1 guards
# have allowed the message, and recorded on the row.
RECIPIENT_POLICY_VERSION = "FD-2026-09-09-16"
RULE_GUARDIAN_ONLY = "guardian_only"   # the minor is not a recipient; every active guardian is
RULE_GUARDIAN_COPY = "guardian_copy"   # the minor stays a recipient; every active guardian is copied
RULE_DIRECT = "direct"                 # adults: no change
RECIPIENT_RULES = (RULE_GUARDIAN_ONLY, RULE_GUARDIAN_COPY, RULE_DIRECT)
_RULE_RANK = {RULE_DIRECT: 0, RULE_GUARDIAN_COPY: 1, RULE_GUARDIAN_ONLY: 2}


ACTION_CREATE_MESSAGE = "create_message"
ACTION_REMOVE_PARTICIPANT = "remove_participant"
COMMUNICATION_ACTIONS = {ACTION_CREATE_MESSAGE, ACTION_REMOVE_PARTICIPANT}

REASON_NO_STUDENT = "no_student_reference"
REASON_NO_MINOR = "no_minor_involved"
REASON_ACTIVE_GUARDIAN_INCLUDED = "active_guardian_included"
REASON_ACTIVE_GUARDIAN_REQUIRED = "active_guardian_required"
REASON_LAST_GUARDIAN_REMOVAL_BLOCKED = "last_guardian_removal_blocked"

_SAFE_METADATA_KEYS = {
    "decision",
    "reason_code",
    "minor_involved",
    "student_profile_ids",
    "required_guardian_count",
    "included_guardian_count",
    "action",
}

_MESSAGE_RESPONSE_PRIVATE_FIELDS = {
    "send_command_key",
    "visible_at",   # FF-28-R001 Unread: when a message was visible, for marks only (core/message_unread)
    "student_profile_id",
    "student_profile_ids",
    "participant_user_ids",
    "guardian_user_ids",
    "minor_recipient_policy",
    "delivery_recipient_policy",
    # FF-28-R011: the request ids that made each correction (retry matching).
    "correction_requests",
    # FF-28-R009 PR 2: shown only through core/message_ack_required.annotate, and only while its switch is on.
    "acknowledgment_required",
    # FF-27 D5: a shared listing is read only as its card (core/directory_shares), never as the stored id.
    "shared_listing_id",
}


def sender_echo(out: Dict[str, Any], doc: Dict[str, Any], viewer_id: Optional[str]) -> Dict[str, Any]:
    """HLF-115, scoped (C47 PR 1): only the sender sees the addressee they chose when delivery went to someone else
    (a withheld guardian); management and the recipients see the real addressee."""
    from core.minor_sender_policy import in_effect  # call time: harnesses stub core modules
    policy = (doc or {}).get("minor_recipient_policy")
    if (isinstance(policy, dict) and policy.get("addressee_withheld") and policy.get("submitted_to_user_id")
            and (not in_effect() or (viewer_id and viewer_id == (doc or {}).get("from_user_id")))):
        out["to_user_id"] = policy["submitted_to_user_id"]
    return out


def message_response_projection(doc: Dict[str, Any], *, viewer_id: Optional[str] = None) -> Dict[str, Any]:
    """Project message rows to the legacy public shape.

    BN5-C stores minor/guardian context so the server can enforce guardian
    inclusion, but the existing inbox API should not expose that linkage data.
    """
    out = dict(doc or {})
    out.pop("_id", None)
    sender_echo(out, doc, viewer_id)
    for key in _MESSAGE_RESPONSE_PRIVATE_FIELDS:
        out.pop(key, None)
    return out


def _clean_ids(values: Optional[Iterable[Any]]) -> List[str]:
    out: List[str] = []
    for value in values or []:
        if value is None:
            continue
        text = str(value).strip()
        if text and text not in out:
            out.append(text)
    return out


def _active_guardian_ids(guardian_links: Iterable[Dict[str, Any]]) -> List[str]:
    ids: List[str] = []
    for link in guardian_links or []:
        if (link.get("status") or "").strip().lower() != GUARDIAN_LINK_ACTIVE:
            continue
        guardian_user_id = link.get("guardian_user_id")
        if guardian_user_id and guardian_user_id not in ids:
            ids.append(guardian_user_id)
    return ids


def _standing_guardian_ids(students: Iterable[Dict[str, Any]], guardian_links: Iterable[Dict[str, Any]]) -> List[str]:
    """The guardians whose own rows for one of these students stand for messages (minor_safety.guardians_who_stand,
    asking COMMUNICATION), in the order of their first active row."""
    links = list(guardian_links or [])
    ids: List[str] = []
    for student in students:
        for guardian_user_id in guardians_who_stand(links, student=student,
                                                    required_scope=AUTHORITY_SCOPE_COMMUNICATION):
            if guardian_user_id not in ids:
                ids.append(guardian_user_id)
    return ids


async def standing_guardian_ids(db: Any, *, student_profile_id: str, guardian_user_ids: Iterable[Any],
                                scope: Optional[str] = AUTHORITY_SCOPE_COMMUNICATION) -> List[str]:
    """Of these guardians (each with an active link), those whose own rows for this student, in any barn, stand
    (minor_safety.guardians_standing_for_student, the rule care_item_instructions.guardian_stands_for_minor reads),
    judged on the student's profile as recorded. Messages ask COMMUNICATION; an adult ward's list and the list built
    inside guardians_judged_by_the_caller ask none."""
    candidates = _clean_ids(guardian_user_ids)
    if not candidates or not student_profile_id:
        return []
    profile = await db[STUDENT_PROFILE_COLLECTION].find_one({"id": student_profile_id}, {"_id": 0})
    if not profile:
        return []
    return await guardians_standing_for_student(db, student=profile, guardian_user_ids=candidates,
                                                required_scope=scope)


def _message_ids(message: Dict[str, Any], key: str) -> List[str]:
    raw = message.get(key)
    if isinstance(raw, str):
        return _clean_ids([raw])
    return _clean_ids(raw)


def _minor_status_from_age(age: Any) -> str:
    try:
        years = int(age)
    except (TypeError, ValueError):
        return MINOR_STATUS_UNKNOWN
    if years < 13:
        return MINOR_STATUS_UNDER_13
    if years < 18:
        return MINOR_STATUS_MINOR_13_TO_17
    return MINOR_STATUS_ADULT


async def _find_one(collection: Any, filt: Dict[str, Any], projection: Optional[Dict[str, int]] = None) -> Optional[Dict[str, Any]]:
    if collection is None:
        return None
    row = await collection.find_one(filt, projection or {"_id": 0})
    return dict(row) if row else None


_age_fence = ContextVar("minor_recipient_age_fence", default=None)


@contextmanager
def fence_recipient_age_sources(store, fence):
    """Order a transactional inbox write with the positive records selected by the age resolver."""
    token = _age_fence.set((store, fence))
    try:
        yield
    finally:
        _age_fence.reset(token)


async def _age_source(db, collection, query):
    coll = db[collection] if collection == STUDENT_PROFILE_COLLECTION else getattr(db, collection, None)
    bound = _age_fence.get()
    if bound is None or bound[0] is not db or coll is None:
        return await _find_one(coll, query)
    row = await coll.find_one(query, {"password_hash": 0})
    if row is not None:
        await bound[1](db, collection, row)
        return {key: value for key, value in row.items() if key != "_id"}
    return None


async def _age_sources(db, collection, query) -> List[Dict[str, Any]]:
    """The rows a query finds, at most 20 (the lead's cap; past 20, the store's order decides which are read), each
    fenced as _age_source fences the one it finds."""
    coll = db[collection] if collection == STUDENT_PROFILE_COLLECTION else getattr(db, collection, None)
    if coll is None:
        return []
    bound = _age_fence.get()
    fenced = bound is not None and bound[0] is db
    rows = await coll.find(query, {"password_hash": 0} if fenced else {"_id": 0}).to_list(20)
    out = []
    for row in rows:
        if fenced:
            await bound[1](db, collection, row)
        out.append({key: value for key, value in row.items() if key != "_id"})
    return out


async def _student_from_profile_id(db: Any, *, barn_id: str, student_id: Any) -> Optional[Dict[str, Any]]:
    sid = str(student_id or "").strip()
    if not sid:
        return None
    return await _age_source(db, STUDENT_PROFILE_COLLECTION, {"id": sid, "barn_id": barn_id})


async def _student_from_rider_row(db: Any, *, barn_id: str, rider: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    if not rider:
        return None
    minor_status = normalize_minor_status(rider.get("minor_status") or MINOR_STATUS_UNKNOWN)
    if minor_status == MINOR_STATUS_UNKNOWN and rider.get("age") is not None:
        minor_status = _minor_status_from_age(rider.get("age"))
    student = {
        "id": f"{_ROW_STAND_IN}{rider.get('id')}",
        "barn_id": rider.get("barn_id") or barn_id,
        "birthdate": rider.get("birthdate"),
        "minor_status": minor_status,
    }
    student["minor_status"] = minor_status_for_student(student)
    if rider.get("student_profile_id"):
        linked = await _student_from_profile_id(db, barn_id=barn_id, student_id=rider["student_profile_id"])
        if linked:
            # Only a live row competes with its profile (the lead's Training ruling, rider_access.is_live_record): an
            # ended row beside it says nothing, and the profile stands as it is.
            from core.rider_access import is_live_record
            return _with_row_status(linked, _row_recorded_status(rider)) if is_live_record(rider) else linked
        return _MissingProfile({
            "id": rider["student_profile_id"],
            "barn_id": rider.get("barn_id") or barn_id,
            "minor_status": MINOR_STATUS_UNKNOWN,
        })
    return student


def _row_recorded_status(rider: Dict[str, Any]) -> str:
    """What a rider row records of an age when it stands beside a student profile: its minor status and date of birth.
    PUT /riders/{id}/age and POST /riders (routes/care.py) write both, with the status worked out from the age or date
    given. A bare ``age`` with no status predates those writes; beside a profile it is not compared (#1194: a stale
    age beside a recorded one mustn't refuse an adult, core/leasee_grants). A recorded minor status stands when the date
    beside it can't be read (an older row): an unreadable date never erases a minor, as leasee_grants reads it too."""
    stored = normalize_minor_status(rider.get("minor_status") or MINOR_STATUS_UNKNOWN)
    read = minor_status_for_student({"birthdate": rider.get("birthdate"), "minor_status": stored})
    return stored if read == MINOR_STATUS_UNKNOWN and stored in _KNOWN_MINOR else read


_ROW_STAND_IN = "rider:"   # the id of a stand-in read from a rider row that links no profile


class _MissingProfile(dict):
    """What a rider row reads when the profile it links can't be found in the row's barn: that id, with no age and no
    guardians. It is never a live profile of the person, so a tie in _student_for_user is not read on it. A copy loses
    the mark and counts as one again, which holds the message (no guardians) and never loosens the rule."""


_KNOWN_MINOR = (MINOR_STATUS_UNDER_13, MINOR_STATUS_MINOR_13_TO_17)
_KNOWN_AGE_RANK = {MINOR_STATUS_ADULT: 0, MINOR_STATUS_MINOR_13_TO_17: 1, MINOR_STATUS_UNDER_13: 2}


def _row_minor_is_stricter(row_status: str, profile_status: Optional[str]) -> bool:
    """G-011's one rule, which every reader of a rider row here goes through (_student_from_rider_row,
    _recorded_student_for_user and _student_for_user): a record that states a known minor age (under 13 or 13 to 17)
    stands for the person when it is stricter than the profile beside it, or when there is no profile. Stricter is the
    gate's order (minor_safety: unknown, under 13, 13 to 17, adult), so a profile with no age stays unknown beside a
    row under 13. A record with no age, or an unknown one, says nothing against a profile, so it never makes a known
    adult unknown."""
    if row_status not in _KNOWN_MINOR:
        return False
    if profile_status is None:
        return True
    unknown = _GATE_ORDER[MINOR_STATUS_UNKNOWN]
    return _GATE_ORDER[row_status] > _GATE_ORDER.get(normalize_minor_status(profile_status), unknown)


def _strictest_known(records: Iterable[Optional[Dict[str, Any]]], barn_id: Optional[str] = None, *,
                     stated: bool = False) -> Optional[Dict[str, Any]]:
    """The record whose known age is strictest: an age is a fact about the person, not the barn, so the strictest one
    recorded anywhere wins. A record with no known age is taken only when none has one. On a tie, this barn's record,
    then the lowest id, so the order the records were written in never decides.

    With ``stated`` (an account with no age of its own, _weighed_records), a record that states a minor beside a date
    that can't be read is weighed, beside a known age, as the minor it states, as leasee_grants.known_minor reads it
    (_as_stated_minor; the lead's ruling 3 on G-011): an adult's age elsewhere never outweighs it. It is returned as it
    is, so it reads unknown. On a tie with a record that reads that age, the record that reads it stands."""
    found = sorted((record for record in records if record),
                   key=lambda record: (record.get("barn_id") != barn_id, str(record.get("id") or ""),
                                       str(record.get("barn_id") or "")))
    if not any(minor_status_for_student(record) in _KNOWN_AGE_RANK for record in found):
        return found[0] if found else None
    ranks = {id(record): (_KNOWN_AGE_RANK.get(minor_status_for_student(_as_stated_minor(record) if stated else record)),
                          minor_status_for_student(record) in _KNOWN_AGE_RANK) for record in found}
    return max((record for record in found if ranks[id(record)][0] is not None), key=lambda record: ranks[id(record)])


def _as_stated_minor(record: Dict[str, Any]) -> Dict[str, Any]:
    """The record as the known minor it states. A minor status beside a date of birth that can't be read, or is in the
    future, reads unknown (minor_status_for_student); leasee_grants reads each on its own, so the status counts there.
    Read without that date, and the basis that rests on it, it counts here too. Any other record is unchanged."""
    if minor_status_for_student(record) != MINOR_STATUS_UNKNOWN \
            or normalize_minor_status(record.get("minor_status")) not in _KNOWN_MINOR:
        return record
    return {key: value for key, value in record.items() if key not in ("birthdate", AGE_BASIS_FIELD)}


def _only_states(record: Optional[Dict[str, Any]]) -> Optional[str]:
    """The known minor a record states beside a date of birth that can't be read (_as_stated_minor), or None: such a
    record reads unknown, and is weighed as that minor only where the account holds no age (_strictest_known)."""
    if not record or minor_status_for_student(record) != MINOR_STATUS_UNKNOWN:
        return None
    stated = minor_status_for_student(_as_stated_minor(record))
    return stated if stated in _KNOWN_MINOR else None


def _same_rule_as_under_13(one: Optional[Dict[str, Any]], other: Optional[Dict[str, Any]]) -> bool:
    """Whether one answer only states a minor (it reads unknown, _only_states) and the other reads under 13. Both give
    the same rule, guardian only, so neither is stricter, and the tie in _student_for_user decides whose guardians are
    read. Beside an answer that reads 13 to 17 there is no tie: unknown is guardian only, stricter than its copy."""
    return any(_only_states(a) and b and minor_status_for_student(b) == MINOR_STATUS_UNDER_13
               for a, b in ((one, other), (other, one)))


def _records_what_is_stated(read: Optional[Dict[str, Any]], beside: Optional[Dict[str, Any]]) -> bool:
    """Whether a row's read records a known minor at least as strict as the one ``beside`` only states. On that tie the
    record that reads the age stands, as in _strictest_known, so the profile's unreadable date never decides."""
    stated = _only_states(beside)
    status = minor_status_for_student(read) if read else None
    return bool(stated) and status in _KNOWN_MINOR and _KNOWN_AGE_RANK[status] >= _KNOWN_AGE_RANK[stated]


def _with_stated_minor(read: Dict[str, Any], rider: Dict[str, Any], typed_age_counts: bool) -> Dict[str, Any]:
    """A live row's read of the person as the known minor the row itself states, where the read says unknown, or gives
    an ended profile's adult age. A bare typed age counts only where no live profile records an age, as leasee_grants
    has it: a stale one beside a recorded one mustn't refuse an adult (#1194)."""
    from core.rider_access import is_live_record
    status = _row_recorded_status(rider)
    if status == MINOR_STATUS_UNKNOWN and typed_age_counts:
        status = _minor_status_from_age(rider.get("age"))
    said = minor_status_for_student(read)
    if status not in _KNOWN_MINOR or said in _KNOWN_MINOR or (said == MINOR_STATUS_ADULT and is_live_record(read)):
        return read
    return _as_stated_minor(_with_status(read, status))


def _distinct(rows: Iterable[Dict[str, Any]]) -> List[Dict[str, Any]]:
    out, seen = [], set()
    for row in rows:
        key = str(row.get("id") or "").strip()
        if key and key in seen:
            continue
        seen.add(key)
        out.append(row)
    return out


def _with_row_status(profile: Dict[str, Any], row_status: str) -> Dict[str, Any]:
    """The profile, unless a rider row records a stricter status for the same person. PUT /riders/{id}/age writes the
    row only, so the two can disagree: a row recorded as a minor is a minor while the profile still says adult. The
    copy keeps the profile's id, so its guardians are the ones read. A row with no readable age says nothing, and the
    profile decides."""
    if not _row_minor_is_stricter(row_status, minor_status_for_student(profile)):
        return profile
    return _with_status(profile, row_status)


def _with_status(record: Dict[str, Any], status: str) -> Dict[str, Any]:
    """The record carrying an age read elsewhere. Its date basis describes its own status, so it goes with it and can't
    relax the new one; a date of birth it keeps still counts, as minor_status_for_student reads the two (the stricter,
    by the gate's order), so one that can't be read leaves the record unknown, as it does the record alone."""
    out = {key: value for key, value in record.items() if key != AGE_BASIS_FIELD}
    out["minor_status"] = status
    return out


def _remember_student(students: list[Dict[str, Any]], seen: set[str], student: Optional[Dict[str, Any]]) -> None:
    if not student:
        return
    student_id = str(student.get("id") or "").strip()
    if not student_id:
        return
    if student_id not in seen:
        students.append(student)
        seen.add(student_id)
        return
    # The same profile read another way (through a rider row that records a stricter age) keeps the stricter read.
    for index, kept in enumerate(students):
        if str(kept.get("id") or "").strip() == student_id:
            kept_status = minor_status_for_student(kept)
            if _stricter(kept_status, minor_status_for_student(student)) != kept_status:
                students[index] = student
            return


def minor_communication_gate(
    *,
    actor_user: Dict[str, Any],
    message: Dict[str, Any],
    students: Iterable[Dict[str, Any]],
    guardian_links: Iterable[Dict[str, Any]],
    participants: Optional[Iterable[str]] = None,
    action: str = ACTION_CREATE_MESSAGE,
) -> Dict[str, Any]:
    """Return the BN5-C communication decision.

    The guard activates only when a student profile is referenced. Unknown-age
    and minor students require an active guardian whose own link rows for the
    student stand (``guardian_links`` holds them all, in any barn). Adult
    students do not.
    """
    student_rows = list(students or [])
    student_ids = _clean_ids([student.get("id") for student in student_rows])
    if not student_rows:
        return {
            "decision": DECISION_ALLOW,
            "reason_code": REASON_NO_STUDENT,
            "minor_involved": False,
            "student_profile_ids": [],
            "required_guardian_user_ids": [],
            "included_guardian_user_ids": [],
            "action": action,
        }

    guarded_students = [
        student for student in student_rows
        if requires_guardian(minor_status_for_student(student))
    ]
    if not guarded_students:
        return {
            "decision": DECISION_ALLOW,
            "reason_code": REASON_NO_MINOR,
            "minor_involved": False,
            "student_profile_ids": student_ids,
            "required_guardian_user_ids": [],
            "included_guardian_user_ids": [],
            "action": action,
        }

    guarded_ids = set(_clean_ids([student.get("id") for student in guarded_students]))
    relevant_links = [
        link for link in (guardian_links or [])
        if link.get("student_profile_id") in guarded_ids
    ]
    required_guardian_ids = _standing_guardian_ids(guarded_students, relevant_links)
    included_ids = set(_message_ids(message, "guardian_user_ids"))
    participant_ids = set(_clean_ids(participants)) | set(_message_ids(message, "participant_user_ids"))
    if message.get("to_user_id"):
        participant_ids.add(str(message["to_user_id"]))
    included_guardians = sorted(set(required_guardian_ids) & (included_ids | participant_ids))

    if action == ACTION_REMOVE_PARTICIPANT:
        removing = str(message.get("remove_user_id") or "").strip()
        remaining_guardians = [gid for gid in included_guardians if gid != removing]
        if removing in required_guardian_ids and not remaining_guardians:
            return {
                "decision": DECISION_BLOCK,
                "reason_code": REASON_LAST_GUARDIAN_REMOVAL_BLOCKED,
                "minor_involved": True,
                "student_profile_ids": student_ids,
                "required_guardian_user_ids": required_guardian_ids,
                "included_guardian_user_ids": included_guardians,
                "action": action,
            }

    if not included_guardians:
        return {
            "decision": DECISION_REQUIRE_GUARDIAN,
            "reason_code": REASON_ACTIVE_GUARDIAN_REQUIRED,
            "minor_involved": True,
            "student_profile_ids": student_ids,
            "required_guardian_user_ids": required_guardian_ids,
            "included_guardian_user_ids": [],
            "action": action,
        }

    return {
        "decision": DECISION_ALLOW,
        "reason_code": REASON_ACTIVE_GUARDIAN_INCLUDED,
        "minor_involved": True,
        "student_profile_ids": student_ids,
        "required_guardian_user_ids": required_guardian_ids,
        "included_guardian_user_ids": included_guardians,
        "action": action,
    }


def audit_safe_minor_communication_metadata(gate: Dict[str, Any]) -> Dict[str, Any]:
    """Project safe communication-guard metadata for audit rows."""
    out = {
        "decision": gate.get("decision"),
        "reason_code": gate.get("reason_code"),
        "minor_involved": bool(gate.get("minor_involved")),
        "student_profile_ids": _clean_ids(gate.get("student_profile_ids")),
        "required_guardian_count": len(_clean_ids(gate.get("required_guardian_user_ids"))),
        "included_guardian_count": len(_clean_ids(gate.get("included_guardian_user_ids"))),
        "action": gate.get("action"),
    }
    return {key: value for key, value in out.items() if key in _SAFE_METADATA_KEYS and value is not None}


async def message_minor_communication_gate(
    *,
    db,
    actor_user: Dict[str, Any],
    message: Dict[str, Any],
) -> Dict[str, Any]:
    """Evaluate the existing `/messages` create payload against BN5-C rules."""
    student_profile_id = message.get("student_profile_id")
    if not student_profile_id:
        return minor_communication_gate(
            actor_user=actor_user,
            message=message,
            students=[],
            guardian_links=[],
            participants=[],
            action=ACTION_CREATE_MESSAGE,
        )

    barn_id = actor_user.get("barn_id") or "primary"
    student = await db[STUDENT_PROFILE_COLLECTION].find_one(
        {"id": student_profile_id, "barn_id": barn_id},
        {"_id": 0},
    )
    if not student:
        return {
            "decision": DECISION_BLOCK,
            "reason_code": "student_profile_not_found",
            "minor_involved": True,
            "student_profile_ids": [student_profile_id],
            "required_guardian_user_ids": [],
            "included_guardian_user_ids": [],
            "action": ACTION_CREATE_MESSAGE,
        }

    links = await db.guardian_links.find(
        {
            "barn_id": barn_id,
            "student_profile_id": student_profile_id,
            "status": GUARDIAN_LINK_ACTIVE,
        },
        {"_id": 0},
    ).to_list(100)
    # G-153: each such guardian's own rows for the student, in any barn, so the gate judges them whole.
    rows = await load_guardian_rows_for_student(db, student_profile_id=student_profile_id,
                                                guardian_user_ids=_active_guardian_ids(links))
    return minor_communication_gate(
        actor_user=actor_user,
        message=message,
        students=[student],
        guardian_links=rows,
        participants=message.get("participant_user_ids") or [],
        action=ACTION_CREATE_MESSAGE,
    )


async def message_guardian_minor_safeguarding_gate(
    *,
    db,
    actor_user: Dict[str, Any],
    message: Dict[str, Any],
    action: str = ACTION_CREATE_MESSAGE,
) -> Dict[str, Any]:
    """Run the V1.1 guard against actual message participants.

    The older BN5 helper accepted an optional `student_profile_id`. This
    evaluator closes the omission path by also resolving student rows from
    same-barn participant user ids when the caller omits student metadata.
    """
    barn_id = actor_user.get("barn_id") or "primary"
    explicit_student_ids = _clean_ids([message.get("student_profile_id")])
    explicit_student_ids.extend(_clean_ids(message.get("student_profile_ids")))
    participant_ids = set(_clean_ids(message.get("participant_user_ids")))
    participant_ids |= set(_clean_ids(message.get("guardian_user_ids")))
    if message.get("to_user_id"):
        participant_ids.add(str(message["to_user_id"]))
    if actor_user.get("id"):
        participant_ids.add(str(actor_user["id"]))

    students: list[Dict[str, Any]] = []
    seen: set[str] = set()
    for student_id in explicit_student_ids:
        _remember_student(students, seen, await _student_from_profile_id(db, barn_id=barn_id, student_id=student_id))
    for participant_id in sorted(participant_ids):
        for field in ("user_id", "rider_user_id", "minor_user_id", "student_user_id"):
            _remember_student(
                students,
                seen,
                await _find_one(db[STUDENT_PROFILE_COLLECTION], {"barn_id": barn_id, field: participant_id}, {"_id": 0}),
            )

        riders = getattr(db, "riders", None)
        for field in ("id", "user_id", "rider_user_id", "minor_user_id", "student_user_id"):
            rider = await _find_one(riders, {"barn_id": barn_id, field: participant_id}, {"_id": 0})
            _remember_student(students, seen, await _student_from_rider_row(db, barn_id=barn_id, rider=rider))

        linked_guardians = await load_verified_guardian_linked_students(
            db,
            barn_id=barn_id,
            guardian_user_id=participant_id,
            status=GUARDIAN_LINK_ACTIVE,
        )
        for linked in linked_guardians:
            _remember_student(students, seen, linked.get("student"))

    links, consents = await load_guardian_minor_authority_rows(
        db,
        barn_id=barn_id,
        student_profile_ids=[student.get("id") for student in students],
        workflow=WORKFLOW_MESSAGING,
    )
    return guardian_minor_workflow_gate(
        workflow=WORKFLOW_MESSAGING,
        students=students,
        guardian_links=links,
        workflow_consents=consents,
        barn_id=barn_id,
        participant_user_ids=participant_ids,
        scope_reference=str(message.get("thread_id") or message.get("id") or "direct_message"),
        policy_version="messaging-v1",
        consent_required=False,
        require_guardian_participant=True,
        action=action,
    )


# ---------------------------------------------------------------------------
# FD-2026-09-09-16 — recipient rules for minors
# ---------------------------------------------------------------------------

_STUDENT_USER_FIELDS = ("linked_user_id", "user_id", "rider_user_id", "minor_user_id", "student_user_id")
_RIDER_USER_FIELDS = ("id", "user_id", "rider_user_id", "minor_user_id", "student_user_id")


def recipient_rule_for(minor_status: Any) -> str:
    """Guardian-only under 13, guardian-copy for 13 to 17, direct for adults.
    Unknown age fails closed to guardian-only, as every other minor rule
    does."""
    status = normalize_minor_status(minor_status)
    if status == MINOR_STATUS_ADULT:
        return RULE_DIRECT
    if status == MINOR_STATUS_MINOR_13_TO_17:
        return RULE_GUARDIAN_COPY
    return RULE_GUARDIAN_ONLY


async def _student_for_user(db: Any, *, barn_id: str, user_id: str) -> Optional[Dict[str, Any]]:
    """The minor classification behind a user id, from the recipient's own
    records, never from the sender's barn (FD-2026-09-20-02/03, C2).

    ``_answer_for_user`` weighs the records. An ended one (an archived or
    deleted profile, rider_access.is_live_record) may tighten the answer and
    never loosen it: where the person has live records as well, they are
    weighed again without the ended ones, and the answer with them stands only
    when it is stricter by the gate's order. For the same age the live
    records' profile is read, so its guardians are, unless that answer is on
    no live profile. With no live record, the ended ones speak. The person's
    records are the profiles and rider rows found for the login; a profile
    read through a row, or a stand-in built from one, is not a live record of
    the person, though an ended profile reached that way is an ended one. The
    live profiles a tie may be read on are those either weighing reads, by id
    and barn, never a stand-in for a linked profile that can't be found, even
    where a live profile in another barn shares its id.
    """
    from core.rider_access import is_live_record
    user_row = await _age_source(db, "users", {"id": user_id})
    found: List[Dict[str, Any]] = []
    reached: List[Dict[str, Any]] = []
    student = await _answer_for_user(db, barn_id=barn_id, user_id=user_id, user_row=user_row, seen=found,
                                     reached=reached)
    if not any(is_live_record(record) for record in found) \
            or all(is_live_record(record) for record in found + reached):
        return student
    standing = await _answer_for_user(db, barn_id=barn_id, user_id=user_id, user_row=user_row, live_only=True,
                                      reached=reached)
    with_ended, without = (_GATE_ORDER[minor_status_for_student(one) if one else MINOR_STATUS_ADULT]
                           for one in (student, standing))
    if with_ended != without and not _same_rule_as_under_13(student, standing):
        return student if with_ended > without else standing
    live_profiles = {(str(record.get("id")), record.get("barn_id")) for record in found + reached
                     if is_live_record(record) and record.get("id") and not isinstance(record, _MissingProfile)
                     and not str(record["id"]).startswith(_ROW_STAND_IN)}
    on_live = standing and (str(standing.get("id") or ""), standing.get("barn_id")) in live_profiles
    return standing if on_live else student


async def _answer_for_user(db: Any, *, barn_id: str, user_id: str, user_row: Optional[Dict[str, Any]],
                           live_only: bool = False, seen: Optional[List[Dict[str, Any]]] = None,
                           reached: Optional[List[Dict[str, Any]]] = None) -> Optional[Dict[str, Any]]:
    """One weighing of the login's records, every one of them or (``live_only``) the live ones. ``seen`` collects the
    profiles and rows found for the login, ``reached`` what is read through the rows (_weighed_records).

    Order: the student profile the account links (``users.student_profile_id``)
    when it has one. A live rider row naming the user, or linking one of their
    profiles, stands for it instead when the row records a known minor stricter
    than it by the gate's order (the barn records ages on the row, PUT
    /riders/{id}/age). Where the account holds an age of its own, a student
    profile naming the user also stands for it when it says a known minor
    stricter than it, by _stricter as on main (the strictest such profile is
    read). Where the account holds none, only a live row's age stands over the
    linked profile, weighed against that profile and read on it whichever barn
    asks, and another profile never stands over it or in for it, as on main.
    With no linked profile, the barn records speak
    (_weighed_records): a student profile naming the user in any barn
    (``linked_user_id`` is what issue-login writes), weighed against a rider
    row naming them; with no such profile, the rider row. An age the
    account holds for itself (issue-login and rider sign-up write one) is
    weighed last and never hides a minor a live record states, in any barn
    (leasee_grants.known_minor's rule; the one difference is a bare typed age
    beside a live recorded adult one, which doesn't refuse the adult here).
    ``barn_id`` is the barn asking (the sender's, a reader's or the horse's):
    a stand-in with no barn of its own takes it, a tie between records goes to
    its record, and an age a live rider row in another barn records is read on
    its record of the person (_weighed_records), except where the account
    links a profile and holds no age of its own. A rider account with none of
    these is unknown age (FF-04-R008).
    Any other id with no user, profile or rider anywhere is an adult by the
    6 Sep account rule and is not listed.
    """
    from core.rider_access import is_live_record
    seen = seen if seen is not None else []
    reached = reached if reached is not None else []
    own_profile = user_row.get("student_profile_id") if user_row else None
    linked = None
    if own_profile:
        linked = await _age_source(db, STUDENT_PROFILE_COLLECTION, {"id": str(own_profile)})
        if live_only and linked and not is_live_record(linked):
            linked = None
    records = {"barn_id": barn_id, "user_id": user_id, "profile_id": own_profile, "live_only": live_only, "seen": seen,
               "reached": reached}
    if user_row and (user_row.get("minor_status") or user_row.get("birthdate")):
        # FF-04-R008: an age the account holds for itself (a rider may record
        # their own) never hides a minor a record states elsewhere. Each record
        # is read for the known minor it states (known_minor_only), and it
        # stands over the linked profile, or over the answer the account's own
        # age gives where that profile records none.
        recorded, from_row = await _weighed_records(db, **records, known_minor_only=True)
        student = _with_account_age(linked, user_row, barn_id)
        if _recorded_stands(recorded, from_row, linked) or _recorded_minor_is_stricter(recorded, student):
            answer = _with_account_age(recorded, user_row, barn_id)
            # The account's own under-13 date isn't replaced by a 13 to 17 record's.
            if not _known_minor_is_stricter(student, answer):
                return answer
        return student
    if linked:
        # A live rider row the barn records this person's age on (PUT /riders/{id}/age) can be stricter than the
        # profile their login links: a minor there is a minor here. The rows are weighed against that profile, a
        # row's age that stands is read on it whichever barn asks, and another profile never stands over it or in
        # for it, as on main (G-011 ruling (A)).
        recorded, from_row = await _weighed_records(db, **records, linked_only=True)
        return recorded if from_row and _recorded_stands(recorded, from_row, linked) else linked
    recorded = (await _weighed_records(db, **records))[0]
    if recorded:
        return recorded
    # FF-04-R008: a rider account with no age anywhere (an invited rider
    # records none) is unknown age, so guardian-only, never a direct adult.
    if user_row and str(user_row.get("role") or "").strip().lower() == "rider":
        return {"id": "", "barn_id": user_row.get("barn_id") or barn_id, "minor_status": MINOR_STATUS_UNKNOWN}
    return None


def _with_account_age(record: Optional[Dict[str, Any]], user_row: Dict[str, Any], barn_id: str) -> Dict[str, Any]:
    """The record with the age the account holds for itself, or a stand-in carrying that age alone."""
    student = dict(record) if record else {
        "id": str(user_row.get("student_profile_id") or ""),
        "barn_id": user_row.get("barn_id") or barn_id,
    }
    # The account's own status never loosens a linked profile's; the
    # stricter of the two wins through minor_status_for_student.
    student["minor_status"] = _stricter(student.get("minor_status"), user_row.get("minor_status"))
    student["birthdate"] = student.get("birthdate") or user_row.get("birthdate")
    if minor_status_for_student(student) == MINOR_STATUS_ADULT and record \
            and minor_status_for_student(record) in _KNOWN_MINOR:
        # The account says "unknown", which is stricter than 13 to 17 (_stricter), and an adult's date (the record's,
        # or the account's own where the record has none) would then settle that unknown as an adult. It settles
        # nothing: the record states a minor beside it.
        student.pop("birthdate")
    return student


def _known_minor_is_stricter(one: Dict[str, Any], other: Dict[str, Any]) -> bool:
    """Whether both read as known ages and the first is a stricter minor."""
    ranks = [_KNOWN_AGE_RANK.get(minor_status_for_student(record)) for record in (one, other)]
    return None not in ranks and ranks[0] > ranks[1]


def _recorded_minor_is_stricter(recorded: Optional[Dict[str, Any]], linked: Optional[Dict[str, Any]]) -> bool:
    """Whether a barn record names a known minor (under 13 or 13 to 17) and is stricter than the linked profile, so it
    stands for the person: a record with no age, or an unknown one, never makes the linked profile's adult unknown."""
    return bool(recorded) and _row_minor_is_stricter(minor_status_for_student(recorded),
                                                     minor_status_for_student(linked) if linked else None)


def _recorded_stands(recorded: Optional[Dict[str, Any]], from_row: bool, linked: Optional[Dict[str, Any]]) -> bool:
    """Whether the barn records' answer stands for the person over the profile their login links. An age a live rider
    row records is weighed by the gate's order (the lead's ruling, _row_minor_is_stricter); a profile's, by _stricter,
    as before G-011: it stands when it names a known minor stricter than the linked profile. A profile can stand only
    where the account holds an age of its own, as on main; for an account with none, _student_for_user asks about a
    live row's age alone."""
    if not recorded:
        return False
    if from_row:
        return _recorded_minor_is_stricter(recorded, linked)
    status = minor_status_for_student(recorded)
    own = minor_status_for_student(linked) if linked else None
    return status in _KNOWN_MINOR and (own is None or _stricter(own, status) != own)


async def _recorded_student_for_user(db: Any, *, barn_id: str, user_id: str,
                                     profile_id: Optional[str] = None) -> Optional[Dict[str, Any]]:
    """What the barn records keep of this login's age, in every barn (_weighed_records)."""
    return (await _weighed_records(db, barn_id=barn_id, user_id=user_id, profile_id=profile_id))[0]


async def _weighed_records(db: Any, *, barn_id: str, user_id: str, profile_id: Optional[str] = None,
                           linked_only: bool = False, known_minor_only: bool = False, live_only: bool = False,
                           seen: Optional[List[Dict[str, Any]]] = None,
                           reached: Optional[List[Dict[str, Any]]] = None) -> Tuple[Optional[Dict[str, Any]], bool]:
    """What the barn records keep of this login's age, in every barn: an age is a fact about the person, not the barn.
    The records are every student profile naming the login and the login's own (``profile_id``, from
    users.student_profile_id, whether or not it names the login), and every rider row linked to it: a row naming the
    login, or a row linking one of those profiles, which is how POST /riders links one (``student_profile_id`` only).

    The strictest profile stands, as it is read, unless a live rider row records a known minor stricter than it by the
    gate's order (the barn records ages on the row, PUT /riders/{id}/age); then the strictest such row's age does. An
    ended row says nothing beside a profile (the lead's Training ruling, rider_access.is_live_record). With no profile
    (none names the login, and the login links none), the strictest live row stands. When no row is live, an ended row
    is the only record of an age, and the ended rows are weighed as live ones are (the lead's ruling (a)): a recorded
    age first, then the strictest. An ended row that links a profile is read as that profile alone, its own age unread
    (_student_from_rider_row).

    With ``live_only`` the ended records are left out, and _student_for_user compares the two answers. A live row that
    links an ended profile counts there as a row that links none (_without_ended_link). ``seen`` collects the profiles
    and rows found, and ``reached`` each row's read (a profile it links, or a stand-in built from the row) and, where
    the account's own age is weighed, the live profiles its rows link that record a known minor and are not already
    the person's own.

    When the winning read is a live row's age on a record in another barn (the profile the row links, or the profile
    it is weighed against), the age is applied to this barn's record of the person, so this barn's guardians are the
    ones read: the login's own profile when it is in this barn, else this barn's strictest profile
    naming the login, else this barn's strictest record read through a row. With none, or when the winning
    record has itself ended (a live row can link an ended profile), or no row is live (a row read without a profile
    carries no ended marker of its own), it stands as read. That record keeps its own date of birth, so where the date
    can't be read, or is in the future, the age reads unknown there. ``barn_id`` is the barn asking, as the caller
    passes it. The flag says whether a row's age won, for _recorded_stands.

    With ``linked_only`` (a login that links a profile and holds no age of its own, _student_for_user), the rows are
    weighed against the login's own profile rather than the strictest one, each on what it records alone (a row
    linking another profile does not bring that profile's age). A row's age that stands is read on that profile,
    whichever barn asks, and with none stricter than it, that profile is the answer: another profile never stands over
    it or in for it (G-011 ruling (A)), so neither its id, its guardians nor its date of birth come along.

    With ``known_minor_only`` (a login that holds an age of its own, _student_for_user), the caller takes the answer
    only when it names a known minor, and an unknown would let the account's own age hide a minor (FF-04-R008). So each
    record counts for the known minor it states, as leasee_grants reads it: a minor status stands though the date
    beside it can't be read (_as_stated_minor), a live row's stands on a profile that holds no known age
    (_with_stated_minor) and on this barn's record though that record's date can't be read, and a live profile is read
    behind an ended row naming the login. Without it, an unknown stays unknown."""
    from core.rider_access import is_live_record
    profiles: List[Dict[str, Any]] = []
    for field in _STUDENT_USER_FIELDS:
        profiles += await _age_sources(db, STUDENT_PROFILE_COLLECTION, {field: user_id})
    if profile_id:
        # The profile the login links is the person's own, whether or not it names the login (_student_for_user).
        profiles.append(await _age_source(db, STUDENT_PROFILE_COLLECTION, {"id": str(profile_id)}) or {})
    profiles = _distinct(found for found in profiles if found)
    rows: List[Dict[str, Any]] = []
    for field in _RIDER_USER_FIELDS:
        rows += await _age_sources(db, "riders", {field: user_id})
    for own_id in _clean_ids([profile_id, *[found.get("id") for found in profiles]]):
        rows += await _age_sources(db, "riders", {"student_profile_id": own_id})
    rows = _distinct(rows)
    if seen is not None:
        seen += profiles + rows
    if known_minor_only:
        profiles = [_as_stated_minor(found) for found in profiles]
    known = {str(found.get("id")): found for found in profiles}   # the person's own, in whichever barn
    if live_only:
        profiles = [found for found in profiles if is_live_record(found)]
        rows = [await _without_ended_link(db, row, known, barn_id) for row in rows if is_live_record(row)]
    own = next((found for found in profiles if profile_id and found.get("id") == str(profile_id)), None)
    on_own = bool(linked_only and own)
    live = [row for row in rows if is_live_record(row)]
    if on_own:
        profile = reads_on = own
    else:
        behind: List[Dict[str, Any]] = []
        if known_minor_only:
            # The profile a row links is judged on its own, as leasee_grants does: an ended row doesn't end it.
            found = [await _age_source(db, STUDENT_PROFILE_COLLECTION, {"id": linked_id}) for linked_id in
                     _clean_ids(row.get("student_profile_id") for row in rows) if linked_id not in known]
            behind = [stated for stated in (_as_stated_minor(one) for one in found if one and is_live_record(one))
                      if minor_status_for_student(stated) in _KNOWN_MINOR]
            if reached is not None:
                reached += behind   # live profiles read through a row: a tie may be read on them
        profile = reads_on = _strictest_known(profiles + behind, barn_id, stated=not known_minor_only)
        if not known_minor_only and _only_states(profile):
            # The strictest profile only states its minor, so its unreadable date would leave any age a row records on
            # it unknown: a row is read on the strictest profile that reads an age, as before the stated minor was
            # weighed, and stands where it records an age at least as strict (_records_what_is_stated).
            reading = _strictest_known(profiles + behind, barn_id)
            if reading and minor_status_for_student(reading) in _KNOWN_AGE_RANK:
                reads_on = reading
    speaking = live or ([] if profile else rows)
    # Where the caller takes a known minor only, a profile with no known age says nothing against a row.
    beside = None if known_minor_only and profile and minor_status_for_student(profile) not in _KNOWN_AGE_RANK \
        else profile
    reads = []
    for rider in speaking:
        linked_id = str(rider.get("student_profile_id") or "").strip()
        if profile and (on_own or not linked_id):
            # A row that links no profile is weighed against the profile naming this user as a linked row is against
            # its own: on what it records, keeping the profile's id and guardians. Read on the login's own profile
            # (linked_only), every row counts for what it records alone, so a row linking another profile never
            # brings that profile's age with it.
            read = _with_row_status(reads_on, _row_recorded_status(rider))
        elif linked_id in known:
            # One of the person's own profiles, read already: the row's age goes on it whichever barn the row is in.
            read = _with_row_status(known[linked_id], _row_recorded_status(rider)) if live else known[linked_id]
        else:
            read = await _student_from_rider_row(db, barn_id=rider.get("barn_id") or barn_id, rider=rider)
            stated = normalize_minor_status(rider.get("minor_status"))
            if not known_minor_only and read and str(read.get("id") or "").startswith(_ROW_STAND_IN) \
                    and stated in _KNOWN_MINOR and minor_status_for_student(read) == MINOR_STATUS_UNKNOWN:
                # The row's date can't be read, so its stand-in reads unknown. It keeps the minor the row states, to
                # be weighed as that minor (_strictest_known), and still reads unknown.
                read = {**read, "minor_status": stated}
        if reached is not None:
            reached.append(read)
        reads.append(read)
    if known_minor_only and live:
        typed_age_counts = not any(is_live_record(found) and minor_status_for_student(found) in _KNOWN_AGE_RANK
                                   for found in profiles)
        reads = [_with_stated_minor(read, rider, typed_age_counts) for read, rider in zip(reads, live)]
    # Only where some profile reads an age (reads_on): with none, a profile a row links never stands over one that
    # states a minor, as before the stated minor was weighed.
    winner = _strictest_known((read for read in reads if not profile or _recorded_minor_is_stricter(read, beside)
                               or reads_on is not profile and _records_what_is_stated(read, beside)),
                              barn_id, stated=not known_minor_only)
    if winner is None:
        return profile, False
    if on_own or winner.get("barn_id") == barn_id or not live or not is_live_record(winner):
        return winner, True
    here = [found for found in profiles if found.get("barn_id") == barn_id]
    identity = next((found for found in here if profile_id and found.get("id") == str(profile_id)), None) \
        or _strictest_known(here, barn_id) \
        or _strictest_known((read for read in reads if read and read.get("barn_id") == barn_id), barn_id)
    if identity is None:
        return winner, True
    moved = _with_status(identity, minor_status_for_student(winner))
    stated = None if known_minor_only else _only_states(winner)
    if stated:
        # The winning record only states its minor: this record says the same, beside the winning record's date, so it
        # reads unknown as that record does and still states the minor (_same_rule_as_under_13).
        carried = {**_with_status(identity, stated),
                   **{key: winner[key] for key in ("birthdate", AGE_BASIS_FIELD) if key in winner}}
        if _only_states(carried) == stated:
            moved = carried
    if known_minor_only and minor_status_for_student(winner) in _KNOWN_MINOR \
            and minor_status_for_student(moved) == MINOR_STATUS_UNKNOWN:
        # This record's own date of birth can't be read, so the moved age reads unknown here, and the caller drops an
        # unknown (_recorded_stands): the row's known minor age stands on this record instead (FF-04-R008).
        moved.pop("birthdate", None)
    if _GATE_ORDER[minor_status_for_student(moved)] < _GATE_ORDER[minor_status_for_student(winner)]:
        # An unknown age moved onto a record whose adult date of birth would settle it as an adult: it settles nothing,
        # and the record reads as the winning one does.
        moved = {key: value for key, value in moved.items() if key not in ("birthdate", AGE_BASIS_FIELD)}
    return moved, True


async def _without_ended_link(db: Any, row: Dict[str, Any], known: Dict[str, Dict[str, Any]],
                              barn_id: str) -> Dict[str, Any]:
    """The row, or the row with no link where the profile it links has ended."""
    from core.rider_access import is_live_record
    linked_id = str(row.get("student_profile_id") or "").strip()
    linked = known.get(linked_id) or await _student_from_profile_id(db, barn_id=row.get("barn_id") or barn_id,
                                                                    student_id=linked_id)
    if not linked or is_live_record(linked):
        return row
    return {key: value for key, value in row.items() if key != "student_profile_id"}


async def barn_records_age_for(db: Any, user: Dict[str, Any]) -> bool:
    """FF-04-R008: whether a barn record (a linked student profile or rider
    row) speaks for this account's age. A rider may record their own date of
    birth only when none does; otherwise the barn corrects it."""
    if user.get("student_profile_id"):
        if await _find_one(db[STUDENT_PROFILE_COLLECTION], {"id": str(user["student_profile_id"])}, {"_id": 0, "id": 1}):
            return True
    return bool(await _recorded_student_for_user(db, barn_id=str(user.get("barn_id") or ""), user_id=str(user.get("id") or ""),
                                                 profile_id=user.get("student_profile_id")))


def _holds_age(row: Optional[Dict[str, Any]]) -> bool:
    if not row:
        return False
    if row.get("birthdate") or row.get("age") is not None:
        return True
    status = str(row.get("minor_status") or "").strip()
    return bool(status) and normalize_minor_status(status) != MINOR_STATUS_UNKNOWN


async def no_age_on_file(db: Any, *, user_id: str) -> bool:
    """Founder C77: whether no record anywhere holds an age for this account, so it is unknown only because
    nothing was ever recorded. The account, the profile it links, every student profile and rider row naming it,
    and the profile each such rider row links: none may hold a birthdate, an age or a status other than unknown.
    The resolver folds a recorded 13-17 profile and an unknown account into unknown (the protective direction);
    this tells the two apart. Any read failure answers False: an age may be on file."""
    try:
        users = getattr(db, "users", None)
        user_row = await _find_one(users, {"id": user_id}, {"_id": 0}) if users is not None else None
        if _holds_age(user_row):
            return False
        if user_row and user_row.get("student_profile_id"):
            linked = await _find_one(db[STUDENT_PROFILE_COLLECTION], {"id": str(user_row["student_profile_id"])}, {"_id": 0})
            if _holds_age(linked):
                return False
        for collection, fields in ((db[STUDENT_PROFILE_COLLECTION], _STUDENT_USER_FIELDS),
                                   (getattr(db, "riders", None), _RIDER_USER_FIELDS)):
            if collection is None:
                continue
            rows = await collection.find({"$or": [{f: user_id} for f in fields]}, {"_id": 0}).to_list(None)
            if any(_holds_age(row) for row in rows):
                return False
            # A rider row's age may live on the profile it links (any barn: stricter than the resolver's read).
            for row in rows:
                if row.get("student_profile_id") and _holds_age(await _find_one(
                        db[STUDENT_PROFILE_COLLECTION], {"id": str(row["student_profile_id"])}, {"_id": 0})):
                    return False
        return True
    except Exception:  # noqa: BLE001 - fail closed: the notice is held
        logger.warning("C77 age check failed; treating the age as possibly on file", exc_info=True)
        return False


def _stricter(a: Any, b: Any) -> str:
    """The more protective of two minor statuses (unknown counts as protective)."""
    rank = {MINOR_STATUS_UNDER_13: 3, MINOR_STATUS_UNKNOWN: 2, "minor_13_to_17": 1, "adult": 0}
    candidates = [normalize_minor_status(v) for v in (a, b) if v]
    if not candidates:
        return MINOR_STATUS_UNKNOWN
    return max(candidates, key=lambda v: rank.get(v, 2))


async def with_minor_reader(db: Any, user: Dict[str, Any]) -> Dict[str, Any]:
    """The reader, marked ``minor_reader`` when the recipient rules treat them as
    a minor (13 to 17, under 13 or unknown age), so barn_scope's message reads
    show them only what names them (founder C47). Barn management is unmarked."""
    from core.barn_scope import is_barn_management
    from core.minor_sender_policy import in_effect
    from core.tenancy import resolve_barn_id
    if not in_effect() or not user.get("id") or is_barn_management(user):
        return user
    resolved = await resolve_minor_recipients(db, barn_id=resolve_barn_id(user), user_ids=[user["id"]])
    return {**user, "minor_reader": True} if resolved else user


async def account_minor_status(db: Any, *, barn_id: str, user_id: str) -> str:
    """One account's age as the recipient rules read it (its own records in any
    barn): a minor status, or adult for an id they do not list (the 6 Sep account
    rule). Document requests take the subject's age from here, never the client."""
    found = await resolve_minor_recipients(db, barn_id=barn_id, user_ids=[user_id])
    return normalize_minor_status(found[0].get("minor_status")) if found else MINOR_STATUS_ADULT


# The scope a minor's listed guardians' links must grant (COMMUNICATION, or none inside
# guardians_judged_by_the_caller), and whether their links are judged at all (not when guardians_as_recorded is the
# innermost block). guardians_judged_by_the_caller sets both; guardians_as_recorded sets only whether they are judged,
# and a list not judged uses no scope. So the innermost block decides.
_LIST_SCOPE: ContextVar[Optional[str]] = ContextVar("minor_guardian_list_scope", default=AUTHORITY_SCOPE_COMMUNICATION)
_LIST_JUDGED: ContextVar[bool] = ContextVar("minor_guardian_list_judged", default=True)


@contextmanager
def guardians_judged_by_the_caller():
    """Within this block resolve_minor_recipients lists a minor's guardians whose rows stand with no scope asked,
    not only those granting COMMUNICATION. For callers that judge every listed guardian again themselves
    (care_item_instructions.guardian_stands_for_minor, with their own scope or none), so the rule decided for them
    stays theirs: a notice asks no scope (lead, 1 Nov 2026), an owner's act its own. Also for callers whose rule asks
    no scope of the link: a guardian's lists of a minor's things (core.guardian_lists) and the notices that reach a
    horse's owner side (core.turnout_approvals.owner_side_recipients). Message routing never uses it. Nested with
    guardians_as_recorded, the innermost block decides."""
    scope_token, judged_token = _LIST_SCOPE.set(None), _LIST_JUDGED.set(True)
    try:
        yield
    finally:
        _LIST_JUDGED.reset(judged_token)
        _LIST_SCOPE.reset(scope_token)


@contextmanager
def guardians_as_recorded():
    """Within this block resolve_minor_recipients lists a minor's guardians as recorded, without judging their links:
    every current guardian with an active link, less those withheld from the minor. Only for missing_ages, whose
    "no guardian linked" states a fact about the record and lets nobody do or read anything. Message routing,
    notices and every act use a judged list. Inside this block, a guardians_judged_by_the_caller block judges the
    links, asking no scope."""
    token = _LIST_JUDGED.set(False)
    try:
        yield
    finally:
        _LIST_JUDGED.reset(token)


async def resolve_minor_recipients(db: Any, *, barn_id: str, user_ids: Iterable[Any]) -> List[Dict[str, Any]]:
    """For every user id that belongs to a minor (or an unknown-age student):
    the rule that applies and the guardians who stand in or are copied: those
    whose own rows for the student stand with COMMUNICATION asked (none asked
    inside guardians_judged_by_the_caller, and the rows not judged at all when
    guardians_as_recorded is the innermost block). Adults and unknown user ids are not
    listed. The recipient is classified from their own records in any barn (C2,
    FD-2026-09-20-02/03); ``barn_id`` is the barn asking, as _student_for_user
    reads it, and a stand-in with no barn of its own takes it."""
    scope, judged = _LIST_SCOPE.get(), _LIST_JUDGED.get()
    out: List[Dict[str, Any]] = []
    for uid in _clean_ids(user_ids):
        student = await _student_for_user(db, barn_id=barn_id, user_id=uid)
        if not student:
            continue
        status = minor_status_for_student(student)
        rule = recipient_rule_for(status)
        if rule == RULE_DIRECT:
            continue
        out.append(await _guardians_item(db, barn_id=barn_id, user_id=uid, student=student, status=status, rule=rule,
                                         scope=scope, judged=judged))
    return out


async def _guardians_item(db: Any, *, barn_id: str, user_id: str, student: Dict[str, Any], status: str,
                          rule: str, scope: Optional[str] = AUTHORITY_SCOPE_COMMUNICATION,
                          judged: bool = True) -> Dict[str, Any]:
    """One person's item: their student profile and the guardians who stand in for them. ``scope`` is the
    authority their links must grant: COMMUNICATION for a minor's messages, none for an adult ward's list and
    inside guardians_judged_by_the_caller. With ``judged`` False they are listed as recorded, their links not
    judged (guardians_as_recorded)."""
    links, _consents = await load_guardian_minor_authority_rows(
        db, barn_id=student.get("barn_id") or barn_id, student_profile_ids=[student.get("id")],
        workflow=WORKFLOW_MESSAGING,
    )
    # G-153: an active row is not enough; each guardian's own rows for the
    # student must stand (standing_guardian_ids), unless the list is read as
    # recorded (guardians_as_recorded). FF-04-R009: nor is a
    # guardian whose own account is ended, suspended or otherwise not current.
    # Neither stands in or is copied. With none left, the recipient rule holds
    # the delivery rather than reaching the minor.
    current = await without_terminated_principals(db, _active_guardian_ids(links))
    standing = (set(await standing_guardian_ids(db, student_profile_id=str(student.get("id") or ""),
                                                guardian_user_ids=current, scope=scope))
                if judged else set(current))
    guardians = [g for g in current if g in standing]
    # G1 WS-E (HLF-115): a guardian who is the subject of an open protected
    # report naming this student is not copied on messages to the student.
    from core.safeguarding import guardian_notice_exceptions
    excluded = await guardian_notice_exceptions(db, str(student.get("id") or ""))
    # Withheld is read from every current guardian with an active link, not only those whose link stands: a guardian
    # withheld from the student stays off a message that names them while their link is active, standing or not.
    withheld = [g for g in current if g in excluded]
    item = {
        "user_id": user_id,
        "student_profile_id": str(student.get("id") or ""),
        "minor_status": status,
        "rule": rule,
        "guardian_user_ids": [g for g in guardians if g not in excluded],
    }
    if withheld:
        item["guardian_notice_exception_applied"] = True
        item["withheld_guardian_user_ids"] = withheld
    return item


async def resolve_adult_wards(db: Any, *, barn_id: str, user_ids: Iterable[Any]) -> List[Dict[str, Any]]:
    """For every user id that belongs to an adult with a guardian link to their student profile: an item shaped as
    resolve_minor_recipients' (``rule`` direct), marked ``adult_ward``, with the guardians who stand in for them by the
    same rules (an active link whose rows stand, with no scope asked, a current account, not withheld from the ward).

    Guardian access doesn't end at 18 (the owner, 21 Dec 2026; the lead on #1672, 7907057020), so the places a guardian
    acts or reads for a ward read this list beside the minors'. It ends once the rider takes over the billing, for each
    guardian who then pays nothing for them (core.rider_billing.guardian_stops). Never message routing: an adult's
    messages go to them alone. Minors, unknown ages and anyone with no link at all are not listed: an unknown age
    stays on the minors' list.
    A link that has ended still lists the adult, with no guardian for it, as resolve_minor_recipients lists a minor;
    each caller then checks a guardian's own link. For people resolve_minor_recipients doesn't list: the record
    _profile_of reads decides here, and the stricter reading of a person's other records is that function's."""
    ids = _clean_ids(user_ids)
    if not ids or not await _linked_to_a_guardian(db, ids):
        return []
    out: List[Dict[str, Any]] = []
    for uid in ids:
        student = await _profile_of(db, barn_id=barn_id, user_id=uid)
        if not student or not str(student.get("id") or "").strip():
            continue
        status = minor_status_for_student(student)
        if recipient_rule_for(status) != RULE_DIRECT:
            continue
        item = await _guardians_item(db, barn_id=barn_id, user_id=uid, student=student, status=status,
                                     rule=RULE_DIRECT, scope=None)
        # A kept link lasts until the rider takes over the billing, and on while the guardian still pays part (the
        # owner, 21 and 24 Dec 2026; the lead on #2233, 8028332064): core.rider_billing.guardian_stops is the one
        # rule, asked once for each guardian. A read it can't make raises, never a yes or a no.
        from core import rider_billing
        student_barn = str(student.get("barn_id") or barn_id)
        item["guardian_user_ids"] = [g for g in item["guardian_user_ids"]
                                     if not await rider_billing.guardian_stops(db, student_barn, student, g)]
        out.append({**item, "adult_ward": True})
    return out


async def _profile_of(db: Any, *, barn_id: str, user_id: str) -> Optional[Dict[str, Any]]:
    """The record behind a person, whatever age the account records for itself (an adult's account often holds its own
    age and names no profile): the profile their account names, as it records it, else what the barn records keep of
    their age in every barn (_recorded_student_for_user), where a live row's stricter age can stand on a profile."""
    user_row = await _age_source(db, "users", {"id": user_id})
    if user_row and user_row.get("student_profile_id"):
        linked = await _age_source(db, STUDENT_PROFILE_COLLECTION, {"id": str(user_row["student_profile_id"])})
        if linked:
            return linked
    return await _recorded_student_for_user(db, barn_id=barn_id, user_id=user_id)


async def _linked_to_a_guardian(db: Any, user_ids: List[str]) -> bool:
    """Whether any guardian link, in any status, names a student profile one of these people could be: the one their
    account names, one that names them, or a rider row's. A quick test before each person's profile is resolved, so
    the many people with no link at all cost four reads in all. Each collection is reached as _age_source reaches
    one, so a store that has none of a kind (some test stores) simply has no such row."""
    links = getattr(db, GUARDIAN_LINK_COLLECTION, None)
    if links is None:
        return False
    profile_ids: set = set()
    users, profiles, riders = (getattr(db, name, None) for name in ("users", STUDENT_PROFILE_COLLECTION, "riders"))
    if users is not None:
        profile_ids |= {str(row["student_profile_id"]) for row in await users.find(
            {"id": {"$in": user_ids}}, {"_id": 0, "student_profile_id": 1}).to_list(len(user_ids))
            if row.get("student_profile_id")}
    if profiles is not None:
        profile_ids |= {str(row["id"]) for row in await profiles.find(
            {"$or": [{f: {"$in": user_ids}} for f in _STUDENT_USER_FIELDS]}, {"_id": 0, "id": 1}).to_list(None)
            if row.get("id")}
    if riders is not None:
        profile_ids |= {str(row["student_profile_id"]) for row in await riders.find(
            {"$or": [{f: {"$in": user_ids}} for f in _RIDER_USER_FIELDS]}, {"_id": 0, "student_profile_id": 1}
        ).to_list(None) if row.get("student_profile_id")}
    if not profile_ids:
        return False
    return await links.find_one({"student_profile_id": {"$in": sorted(profile_ids)}}, {"_id": 1}) is not None


def apply_minor_recipient_rules(message: Dict[str, Any], resolved: Iterable[Dict[str, Any]], *,
                                sender_user_id: Optional[str] = None, named_minor: bool = False,
                                named_withheld: Iterable[str] = ()) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    """Rewrite a /messages payload per FD-2026-09-09-16 and record what was
    done. Returns (message, summary); the message is unchanged (and the
    summary empty) when no minor is among the recipients. ``named_minor``
    and ``named_withheld`` cover a minor the message names only by student
    profile: it counts as concerning a minor, and that student's withheld
    guardians are withheld here too (HLF-115)."""
    from core.minor_sender_policy import in_effect  # call time: harnesses stub core modules
    c47 = in_effect()
    doc = dict(message)
    items = [dict(item) for item in resolved or []]
    if not items and not named_minor:
        return doc, {}
    participants = _clean_ids(doc.get("participant_user_ids"))
    guardians = _clean_ids(doc.get("guardian_user_ids"))
    to_user_id = str(doc.get("to_user_id") or "").strip() or None
    submitted_to = to_user_id
    sender = str(sender_user_id or "").strip() or None
    # The people the sender chose (HLF-115 re-addressing only ever picks one of them).
    chosen = list(_clean_ids(doc.get("participant_user_ids")))
    held: List[str] = []
    added: List[str] = []
    applied: List[Dict[str, Any]] = []
    # G1 WS-E (HLF-115): a guardian under an open protected report about this
    # student is withheld even when the sender named them.
    withheld_guardians: List[str] = []
    for gid in _clean_ids(named_withheld):
        if gid not in withheld_guardians:
            withheld_guardians.append(gid)
    for item in items:
        for gid in _clean_ids(item.get("withheld_guardian_user_ids")):
            if gid not in withheld_guardians:
                withheld_guardians.append(gid)
    if withheld_guardians:
        guardians = [g for g in guardians if g not in withheld_guardians]
        participants = [p for p in participants if p not in withheld_guardians]
    for item in items:
        uid = str(item.get("user_id") or "")
        for gid in _clean_ids(item.get("guardian_user_ids")):
            if gid in withheld_guardians:
                # Withheld for one child the message names: not copied back in
                # through another child it names.
                continue
            if gid not in guardians:
                guardians.append(gid)
                added.append(gid)
            if gid not in participants:
                participants.append(gid)
        is_sender = bool(sender) and uid == sender
        live = [g for g in _clean_ids(item.get("guardian_user_ids")) if g not in withheld_guardians]
        # Under 13 or unknown age: guardians stand in. Founder C47 ("always have guardian attached"):
        # any minor recipient left with no guardian who receives is held too, never reached alone.
        unguarded = c47 and not live
        if (item.get("rule") == RULE_GUARDIAN_ONLY or unguarded) and not is_sender:
            if uid in participants:
                participants.remove(uid)
            if to_user_id == uid:
                to_user_id = next(iter(live if c47 else _clean_ids(item.get("guardian_user_ids"))), None)
            if uid not in held:
                held.append(uid)
        applied.append({
            "user_id": uid,
            "student_profile_id": item.get("student_profile_id"),
            "minor_status": item.get("minor_status"),
            "rule": item.get("rule"),
            "role": "sender" if is_sender else "recipient",
            "guardian_user_ids": _clean_ids(item.get("guardian_user_ids")),
        })
    # HLF-115: a withheld guardian is not the addressee either (they were only
    # dropped from the participants and guardians). The message goes to the
    # first other person the sender chose who still receives it, never someone
    # the rules added; with nobody left the send is refused (compose_message),
    # never left unaddressed, which would reach the barn.
    addressee_withheld = bool(to_user_id) and to_user_id in withheld_guardians
    if addressee_withheld:
        to_user_id = next((p for p in chosen if p in participants and p != sender and p not in held
                           and p not in withheld_guardians), None)
    strictest = max((a["rule"] for a in applied if a["role"] == "recipient"), key=_RULE_RANK.get,
                    default=RULE_GUARDIAN_COPY)
    doc["participant_user_ids"] = participants
    doc["guardian_user_ids"] = guardians
    doc["to_user_id"] = to_user_id
    doc["recipient_rule"] = strictest
    doc["minor_recipient_policy"] = {
        "policy_version": RECIPIENT_POLICY_VERSION,
        "applied": applied,
        "held_from_user_ids": held,
        "guardian_copies_added": added,
        "guardian_notice_exceptions": withheld_guardians,
    }
    if addressee_withheld:
        doc["minor_recipient_policy"]["addressee_withheld"] = True
        doc["minor_recipient_policy"]["submitted_to_user_id"] = submitted_to
    summary = {
        "policy_version": RECIPIENT_POLICY_VERSION,
        "recipient_rule": strictest,
        "rule_counts": {rule: sum(1 for a in applied if a["rule"] == rule) for rule in RECIPIENT_RULES
                        if any(a["rule"] == rule for a in applied)},
        "held_count": len(held),
        "guardian_copies_added_count": len(added),
        "student_profile_ids": _clean_ids(a["student_profile_id"] for a in applied),
    }
    return doc, summary


async def route_minors_named_as_guardians(db: Any, *, actor_user: Dict[str, Any],
                                          message: Dict[str, Any]) -> Dict[str, Any]:
    """A message's ``guardian_user_ids`` is a list the sender's client sends. Someone
    the recipient rules treat as a minor (13 to 17, under 13 or unknown age) is never
    a guardian copy: they are moved to ``participant_user_ids`` before any gate, so
    the same guardian gates, refusals and recipient rule apply as to a minor named
    directly (an under-13 is held, a 13 to 17 has their guardians copied, and
    without them the send is refused). The sender, if listed, is only dropped. Adult
    guardians are untouched (lead, 3 Nov 2026: it reached a minor on main)."""
    listed = _clean_ids(message.get("guardian_user_ids"))
    if not listed:
        return message
    resolved = await resolve_minor_recipients(db, barn_id=actor_user.get("barn_id") or "primary", user_ids=listed)
    minors = {str(item.get("user_id")) for item in resolved}
    if not minors:
        return message
    sender = str(actor_user.get("id") or "")
    doc = dict(message)
    doc["guardian_user_ids"] = [g for g in listed if g not in minors]
    participants = _clean_ids(doc.get("participant_user_ids"))
    doc["participant_user_ids"] = participants + [g for g in listed if g in minors and g != sender and g not in participants]
    return doc


async def apply_message_minor_recipient_rules(*, db: Any, actor_user: Dict[str, Any],
                                              message: Dict[str, Any], request: Any = None
                                              ) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    """The /messages create path: resolve every named recipient (and the
    sender, whose guardians are copied when the sender is a minor), refuse a
    restricted adult-minor pair (FD-2026-09-20-02, before the minor rule so
    guardian copying is never a workaround), then apply the rules."""
    from core import minor_contact_restrictions as mcr  # local: mcr imports minor_safety, not this module
    barn_id = actor_user.get("barn_id") or "primary"
    ids = set(_clean_ids(message.get("participant_user_ids")))
    if message.get("to_user_id"):
        ids.add(str(message["to_user_id"]))
    if actor_user.get("id"):
        ids.add(str(actor_user["id"]))
    resolved = await resolve_minor_recipients(db, barn_id=barn_id, user_ids=sorted(ids))
    await mcr.enforce_for_sender(db, actor_user=actor_user, resolved=resolved, request=request)
    # HLF-115: a minor named only by student profile (their own account not
    # among the recipients) still concerns a minor, and that student's
    # withheld guardians are not reached through it.
    seen = {str(item.get("student_profile_id")) for item in resolved if item.get("student_profile_id")}
    named = sorted({str(x) for x in [message.get("student_profile_id"), *(message.get("student_profile_ids") or [])]
                    if x} - seen)
    named_minor, named_withheld = False, []
    if named:
        from core.safeguarding import guardian_notice_exceptions
        for sid in named:
            student = await _student_from_profile_id(db, barn_id=barn_id, student_id=sid)
            if not student or recipient_rule_for(minor_status_for_student(student)) == RULE_DIRECT:
                continue
            named_minor = True
            named_withheld.extend(sorted(await guardian_notice_exceptions(db, sid)))
    return apply_minor_recipient_rules(message, resolved, sender_user_id=str(actor_user.get("id") or ""),
                                       named_minor=named_minor, named_withheld=named_withheld)


def apply_recipient_list_rules(recipient_user_ids: Iterable[Any], resolved: Iterable[Dict[str, Any]], *,
                               drop_withheld_guardians: bool = False) -> Tuple[List[str], Dict[str, Any]]:
    """The same rules for a plain recipient id list (Group Messaging custom
    audiences): guardian-only minors are replaced by their guardians,
    guardian-copy minors keep their place and their guardians are added.
    A minor left with no guardian is held (founder C47; before it is in effect,
    only with ``drop_withheld_guardians``). ``drop_withheld_guardians``
    (a sender-written text: broadcasts, Group Messaging) also drops a guardian
    withheld for any minor on the list, even one named directly."""
    from core.minor_sender_policy import in_effect  # call time: harnesses stub core modules
    c47 = in_effect()
    ids = _clean_ids(recipient_user_ids)
    items = [dict(item) for item in resolved or []]
    if not items:
        return ids, {}
    withheld: set = set()
    if drop_withheld_guardians:
        # HLF-115: for a sender-written text, a guardian under an open protected
        # report about a minor on the list is dropped even when named directly,
        # and not copied back in through another minor on it (as for /messages).
        # System notices about a person's own horse keep them.
        withheld = {gid for item in items for gid in _clean_ids(item.get("withheld_guardian_user_ids"))}
        ids = [uid for uid in ids if uid not in withheld]
    held: List[str] = []
    added: List[str] = []
    applied: List[Dict[str, Any]] = []
    for item in items:
        uid = str(item.get("user_id") or "")
        item_guardians = _clean_ids(item.get("guardian_user_ids"))
        copied = [gid for gid in item_guardians if gid not in withheld]
        for gid in copied:
            if gid not in ids:
                ids.append(gid)
                added.append(gid)
        if (c47 or drop_withheld_guardians) and not copied and uid in ids:
            # No guardian of this minor is left (withheld, for them or another
            # minor on the list, or none current): nothing reaches them alone
            # (founder C47: "always have guardian attached").
            ids.remove(uid)
            held.append(uid)
        elif item.get("rule") == RULE_GUARDIAN_ONLY and uid in ids:
            ids.remove(uid)
            held.append(uid)
        applied.append({"user_id": uid, "student_profile_id": item.get("student_profile_id"),
                        "minor_status": item.get("minor_status"), "rule": item.get("rule"),
                        "guardian_user_ids": _clean_ids(item.get("guardian_user_ids"))})
    policy = {"policy_version": RECIPIENT_POLICY_VERSION, "applied": applied,
              "held_from_user_ids": held, "guardian_copies_added": added}
    return ids, policy


# ---------------------------------------------------------------------------
# FD-2026-09-20-03 (Requirement B): the recipient rule carried into email and
# SMS delivery. One resolution function that every outbound email or SMS path
# with user-addressed recipients calls; a source-scan test refuses any other.
# ---------------------------------------------------------------------------

DELIVERY_POLICY_VERSION = "FD-2026-09-20-03"
CHANNEL_EMAIL = "email"
CHANNEL_SMS = "sms"
DELIVERY_CHANNELS = (CHANNEL_EMAIL, CHANNEL_SMS)
HELD_MINOR_RULE = "held_minor_rule"                     # under 13 or unknown age: guardians in place
HELD_GUARDIAN_UNDELIVERABLE = "held_guardian_undeliverable"  # canon §27: nothing goes to the minor alone
HELD_NO_ADDRESS = "held_no_address"
HELD_DUPLICATE_ADDRESS = "held_duplicate_address"  # a different user already delivered at this address
HELD_SWITCHED_OFF = "held_switched_off"                 # this person turned this mail off
HELD_CONTACT_RESTRICTION = "guardian_contact_restriction"   # Requirement A, refused before delivery
AS_RECIPIENT = "recipient"
AS_GUARDIAN_COPY = "guardian_copy"
AS_GUARDIAN_IN_PLACE = "guardian_in_place"

# Founder-approved notice templates (canon §29): non-conversational account
# and schedule notices addressed to the account holder, sent from a no-reply
# sender whose replies route to a guarded channel. Only these may reach a
# 13 to 17 recipient without a guardian copy. Adding a name here is a
# founder decision, recorded in docs/MINOR_MESSAGING_RULES.md.
NOTICE_TEMPLATE_ALLOWLIST = frozenset({
    "verify_email",                     # routes/auth.py: address verification
    "email_verified_app_download",      # routes/auth.py: post-verification app link
    "password_reset",                   # routes/auth.py: password reset link
    "onboarding_invite",                # routes/invites.py, routes/student_guardians.py: accept link
    "provider_client_request_signup",   # routes/provider_client_requests.py: signup link to an address with no account (FD-2026-09-28-38 item 3, Phase B)
    "onboarding_nudge",                 # routes/reports.py: setup reminder to a facility admin
    "provider_kyc_notice",              # core/provider_kyc.py: KYC step-up to a provider (an adult)
    "subscription_lifecycle",           # services/subscription_email_dispatcher.py: billing to the account holder
    "task_event_notice",                # notifications.py dispatcher: task and care event summaries
    "sms_privacy_safe_proof",           # notifications.py: the founder's SMS proof text, no content
})
# Founder C47 (Q4, C49): with C47 on, only the account holder's own account-security mail still reaches a 13 to 17
# recipient alone; everything else copies their guardians (design row 17).
ACCOUNT_SECURITY_TEMPLATES = frozenset({"verify_email", "email_verified_app_download", "password_reset"})


def notice_allowlist() -> frozenset:
    from core.minor_sender_policy import in_effect  # call time: harnesses stub core modules
    return ACCOUNT_SECURITY_TEMPLATES if in_effect() else NOTICE_TEMPLATE_ALLOWLIST



# Founder C77 (lead, 3 Nov): the direct notices that still reach an account holder of unknown age, with no age on file
# and no guardian who may receive them, as in_app_notices.ACCOUNT_AND_BILLING_CATEGORIES does in the app. Closed list.
ACCOUNT_AND_BILLING_TEMPLATES = frozenset({"subscription_lifecycle"})


async def notice_addresses(db: Any, *, user_id: Any, address: Optional[str], template: str, source: Dict[str, Any],
                           barn_id: Optional[str] = None) -> Dict[str, Any]:
    """Where a notice sent straight to an account holder's address goes (C47 design row 17). With C47 off, or for
    anyone the recipient rules do not list, it is the caller's address, unchanged. With it on, a minor's goes through
    ``resolve_delivery_recipients``: their guardians are copied or reached instead, and with none deliverable it is
    held. Returns ``{"deliveries": [{"address", "as", "user_id"}], "held": reason or None}`` for ``send_notice``."""
    from core.minor_sender_policy import in_effect  # call time: harnesses stub core modules
    unchanged = {"deliveries": [{"address": address, "as": AS_RECIPIENT, "user_id": str(user_id or "")}] if address else [],
                 "held": None}
    uid = str(user_id or "").strip()
    if not uid or not in_effect():
        return unchanged
    resolved = await resolve_minor_recipients(db, barn_id=barn_id or "primary", user_ids=[uid])
    if not resolved:
        return unchanged
    resolution = await resolve_delivery_recipients(db, channel="email", recipient_user_ids=[uid], source=source, template=template)
    deliveries = [{"address": d["address"], "as": d["as"], "user_id": d["user_id"]} for d in resolution["deliveries"]]
    if deliveries:
        return {"deliveries": deliveries, "held": None}
    if (template in ACCOUNT_AND_BILLING_TEMPLATES and resolved[0].get("minor_status") == MINOR_STATUS_UNKNOWN
            and await no_age_on_file(db, user_id=uid)):
        await audit.record(action="minor_communication.notice_routed", user=None, request=None, resource_type="notice",
                           resource_id=None, metadata={"template": template, "outcome": "account_notice_unknown_age"}, _db=db)
        return unchanged
    return {"deliveries": [], "held": (resolution.get("held") or [{}])[0].get("reason") or "held"}


async def send_notice(routed: Dict[str, Any], send: Any, *, accepted: Any, already: Iterable[str] = ()) -> Dict[str, Any]:
    """Send a ``notice_addresses`` result, one state per person. Guardians go first, and a minor's own copy never goes
    after a guardian's failed: nothing reaches a minor alone. ``already`` are user ids an earlier attempt reached,
    skipped so a retry adds nothing; ``reached`` is that list for the caller to keep (user ids, never addresses).
    ``result`` is the first failure, else the last acceptance; ``failed`` says whether anything failed, whatever a
    mailer returned."""
    done, reached = set(already), []
    failed, blocked, attempted = [], False, 0
    first_failure, last_ok = None, None
    for delivery in sorted(routed["deliveries"], key=lambda d: d["as"] == AS_RECIPIENT):
        if delivery.get("user_id") and delivery["user_id"] in done:
            continue
        if delivery["as"] == AS_RECIPIENT and failed:
            blocked = True
            continue
        attempted += 1
        try:
            result = await send(delivery["address"])
        except Exception as exc:  # noqa: BLE001 - one state per person: the caller decides what a failure means
            logger.exception("notice send failed")
            result = {"status": "error", "error": str(exc), "raised": True}
        if accepted(result):
            reached.append(delivery.get("user_id"))
            last_ok = result
        else:
            if not failed:
                first_failure = result
            failed.append(delivery.get("user_id"))
    return {"reached": [uid for uid in reached if uid], "failed": bool(failed), "blocked": blocked, "attempted": attempted,
            "result": first_failure if failed else last_ok}


async def tell_guardians_of_invite(db: Any, *, email: str, barn_name: str, send: Any, source: Dict[str, Any],
                                   held: bool = False) -> int:
    """With C47 on, a separate notice to the guardians of a minor invited at this address (lead, 3 Nov). An invite
    carries an accept link that acts as the invitee, and a guardian's copy never carries a credential or such a link,
    so the invitee keeps the link and their guardians are told, first name only, with no link. Never blocks the invite:
    reported as a count, and an address with no account has no one to classify. Returns the notices sent."""
    from core.minor_sender_policy import in_effect  # call time: harnesses stub core modules
    if not in_effect():
        return 0
    try:
        user = await db.users.find_one({"email": str(email or "").lower()}, {"_id": 0, "id": 1, "full_name": 1, "name": 1})
        uid = str((user or {}).get("id") or "")
        if not uid or not await resolve_minor_recipients(db, barn_id="primary", user_ids=[uid]):
            return 0
        # Filed with the platform, not the inviting barn: the row is written only for a minor's address, so in the
        # barn's own log it would say which addresses are minors' (as #1449 did for provider client requests).
        from core import audit
        resolution = await resolve_delivery_recipients(db, channel="email", recipient_user_ids=[uid], source=source,
                                                       template=None, audit_barn_id=audit.PLATFORM_AUDIT_BARN_ID)
    except Exception:  # noqa: BLE001 - the invite itself stands
        logger.exception("guardian invite notice failed")
        return 0
    full = str(user.get("full_name") or user.get("name") or "").strip()
    name = full.split()[0] if full else "Your rider"
    place = f"{barn_name} on EquineSync" if barn_name != "EquineSync" else "EquineSync"
    subject = f"{name} was invited to {barn_name}"
    if held:
        # C47 silent hold (core/invite_holds): no invitation went to the child, at any age, and the notice does not
        # say the child can accept (under 13, acceptance is refused). The barn adds them through their guardian.
        text = (f"{name} was invited to join {place}. The invitation was not sent to {name}: on EquineSync, a rider "
                f"under 18, or whose age is not recorded, joins through a parent or guardian. If {name} should join, ask "
                f"{barn_name} to add them through you.")
    else:
        text = f"{name} has been invited to join {place}. They will accept from their own email."
    sent = 0
    for delivery in resolution["deliveries"]:
        if delivery["as"] == AS_RECIPIENT:
            continue
        try:   # one guardian's failure never stops the next
            result = await send(to=delivery["address"], subject=subject, text=text,
                                html=email_look.message(f"<p>{html.escape(text)}</p><p>— EquineSync</p>",
                                                        picture=False))   # this notice never holds a link
            sent += (result or {}).get("status") != "error"
        except Exception:  # noqa: BLE001 - the invite itself stands
            logger.exception("guardian invite notice failed")
    return sent


async def _address_for(db: Any, user_id: str, channel: str) -> Optional[str]:
    """The deliverable address a user has on a channel, or None. Email is the
    account address; SMS needs an opted-in, enabled preference with a number."""
    users = getattr(db, "users", None)
    if channel == CHANNEL_EMAIL:
        row = await _find_one(users, {"id": user_id}, {"_id": 0, "email": 1})
        email = (row or {}).get("email")
        return str(email).strip() or None if email else None
    prefs_coll = getattr(db, "notification_preferences", None)
    prefs = await _find_one(prefs_coll, {"user_id": user_id}, {"_id": 0}) if prefs_coll is not None else None
    if not prefs or not prefs.get("sms_enabled") or (prefs.get("sms_consent_status") or "") != "opted_in":
        return None
    number = prefs.get("sms_phone_number")
    return str(number).strip() or None if number else None


async def _switched_off(db: Any, user_id: str, switches: Iterable[str]) -> bool:
    prefs_coll = getattr(db, "notification_preferences", None)
    prefs = await _find_one(prefs_coll, {"user_id": user_id}, {"_id": 0}) if prefs_coll is not None else None
    return bool(prefs) and any(prefs.get(switch) is False for switch in switches)


async def resolve_delivery_recipients(db: Any, *, channel: str, recipient_user_ids: Iterable[Any],
                                      source: Dict[str, Any], template: Optional[str] = None,
                                      actor_user: Optional[Dict[str, Any]] = None,
                                      request: Any = None, off_switches: Iterable[str] = (),
                                      requested_by: Optional[str] = None,
                                      audit_barn_id: Optional[str] = None,
                                      already_told: Iterable[Any] = ()) -> Dict[str, Any]:
    """Resolve who an email or SMS may go to, and where, before anything is
    handed to Resend or Twilio.

    Returns ``deliveries`` (user id, address, and whether they are the
    recipient, a guardian copy, or a guardian in the minor's place) for the
    caller to send, ``held`` (user id and reason), and ``policy``, the
    record to store beside ``minor_recipient_policy``: it names ids, rules
    and counts, never an address or content.

    ``off_switches``: the preferences that stop this routine email for a person
    who has set one to false (lead, 4 Nov 2026). They're read per person, so a
    minor's switch leaves their guardian's copy alone, and a guardian with one
    off isn't copied, which holds a 13 to 17 recipient as an unreachable
    guardian does. ``requested_by`` asked for this mail, so their own switches
    don't stop it.

    ``audit_barn_id`` files the ``minor_communication.delivery_resolved`` row under that barn, as a system row with
    no actor (the sender's id goes in its metadata as ``sender_user_id``). A provider's client request passes the
    platform barn: the row exists only when the address is a minor's account, so filed in the provider's workspace,
    or as their own actor row (which their data export lists), it would tell them so before the owner answers (P2,
    lead 12 Nov 2026).

    ``already_told``: guardians who already know what this says, because they made the decision it reports
    (FF-24-R003). Each counts as a guardian copied for the minor's rule, so a 13 to 17 recipient is still reached,
    but is sent nothing; the record lists them as ``guardians_already_told``, not as copies.
    """
    from core import minor_contact_restrictions as mcr  # local: avoids an import cycle
    told = {str(t) for t in already_told or () if t}
    if channel not in DELIVERY_CHANNELS:
        raise ValueError(f"unknown delivery channel {channel!r}")
    ids = _clean_ids(recipient_user_ids)
    notice_allowlisted = bool(template) and template in notice_allowlist()
    sender_barn = (actor_user or {}).get("barn_id") or "primary"
    resolved = await resolve_minor_recipients(db, barn_id=sender_barn, user_ids=ids)
    by_user = {str(r["user_id"]): r for r in resolved}
    restricted_students: set = set()
    if actor_user:
        for rule in await mcr.find_violations(db, actor_user=actor_user, resolved=resolved):
            restricted_students.add(rule["student_profile_id"])

    deliveries: List[Dict[str, Any]] = []
    held: List[Dict[str, Any]] = []
    applied: List[Dict[str, Any]] = []
    seen_addresses: set = set()
    delivered_users: set = set()
    hold_reason: Dict[str, str] = {}

    async def _deliver(user_id: str, role: str, *, hold: bool = True) -> bool:
        """One delivery per user per channel (Directive 19 finding F-19-4). A
        guardian who is both a listed recipient and the copy target is
        delivered once and counts as delivered on the second pass, never as
        held. A recipient with no address, or whose address a different user
        already received at, is recorded in ``held`` under its own reason;
        guardian copies (``hold=False``) are not recipients and are never
        listed as held, the minor's outcome says what became of them."""
        if user_id in delivered_users:
            return True
        address = await _address_for(db, user_id, channel)
        reason = None
        if not address:
            reason = HELD_NO_ADDRESS
        elif address.lower() in seen_addresses:
            reason = HELD_DUPLICATE_ADDRESS
        elif off_switches and channel == CHANNEL_EMAIL and user_id != requested_by and await _switched_off(db, user_id, off_switches):
            reason = HELD_SWITCHED_OFF
        if reason:
            if hold:
                held.append({"user_id": user_id, "reason": reason})
                hold_reason[user_id] = reason
            return False
        seen_addresses.add(address.lower())
        delivered_users.add(user_id)
        deliveries.append({"user_id": user_id, "address": address, "as": role})
        return True

    for uid in ids:
        minor = by_user.get(uid)
        if minor is None:
            await _deliver(uid, AS_RECIPIENT)
            continue
        sid = minor.get("student_profile_id")
        if sid in restricted_students:
            held.append({"user_id": uid, "reason": HELD_CONTACT_RESTRICTION})
            applied.append({"user_id": uid, "student_profile_id": sid, "minor_status": minor.get("minor_status"),
                            "rule": minor.get("rule"), "outcome": HELD_CONTACT_RESTRICTION})
            continue
        rule = minor.get("rule")
        guardians = _clean_ids(minor.get("guardian_user_ids"))
        if rule == RULE_GUARDIAN_COPY and notice_allowlisted:
            delivered = await _deliver(uid, AS_RECIPIENT)
            applied.append({"user_id": uid, "student_profile_id": sid, "minor_status": minor.get("minor_status"),
                            "rule": rule, "outcome": "notice_allowlisted" if delivered else hold_reason.get(uid, HELD_NO_ADDRESS),
                            "guardian_user_ids": guardians})
            continue
        copied = []
        told_here = []
        for g in guardians:
            if g in told:   # already knows: counted as copied, never sent
                copied.append(g)
                told_here.append(g)
                continue
            # a guardian who is already delivered counts as copied; otherwise
            # they are added on this channel if deliverable
            if await _deliver(g, AS_GUARDIAN_COPY if rule == RULE_GUARDIAN_COPY else AS_GUARDIAN_IN_PLACE, hold=False):
                copied.append(g)
        if rule == RULE_GUARDIAN_COPY:
            if copied:
                if await _deliver(uid, AS_RECIPIENT):
                    # Every guardian counted already knew (``already_told``): none was sent a copy.
                    outcome = "delivered_guardian_already_told" if copied == told_here else "delivered_with_guardian_copy"
                else:
                    # F-19-4: the outcome says what happened to the minor on
                    # this channel; the guardian copies still went (S1 on staging).
                    outcome = hold_reason.get(uid, HELD_NO_ADDRESS)
            else:
                held.append({"user_id": uid, "reason": HELD_GUARDIAN_UNDELIVERABLE})
                outcome = HELD_GUARDIAN_UNDELIVERABLE
        else:  # guardian_only: under 13 or unknown age
            held.append({"user_id": uid, "reason": HELD_MINOR_RULE if copied else HELD_GUARDIAN_UNDELIVERABLE})
            outcome = (("guardians_already_told" if copied == told_here else "guardians_in_place") if copied
                       else HELD_GUARDIAN_UNDELIVERABLE)
        applied.append({"user_id": uid, "student_profile_id": sid, "minor_status": minor.get("minor_status"),
                        "rule": rule, "outcome": outcome, "guardian_user_ids": guardians,
                        "guardian_copies": [g for g in copied if g not in told_here],
                        **({"guardians_already_told": told_here} if told_here else {})})

    policy = {
        "policy_version": DELIVERY_POLICY_VERSION,
        "channel": channel,
        "template": template,
        "notice_allowlisted": notice_allowlisted,
        "applied": applied,
        "delivered_user_ids": [d["user_id"] for d in deliveries],
        "held": held,
        "guardian_copies_added": [d["user_id"] for d in deliveries if d["as"] != AS_RECIPIENT],
        "guardians_copied": sorted({g for a in applied for g in (a.get("guardian_copies") or [])}),
    }
    n_told = sum(len(a.get("guardians_already_told") or ()) for a in applied)
    told_count = {"guardians_already_told": n_told} if n_told else {}
    if applied:  # only when a minor was involved: an adult-only delivery is not a minor-communication event
        sender = {"sender_user_id": (actor_user or {}).get("id")} if audit_barn_id else {}
        await audit.record(
            action="minor_communication.delivery_resolved", user=None if audit_barn_id else actor_user,
            request=request, barn_id=audit_barn_id,
            resource_type=str(source.get("kind") or "delivery"), resource_id=str(source.get("id") or "") or None,
            metadata={"policy_version": DELIVERY_POLICY_VERSION, "channel": channel, "template": template,
                      "recipients": len(ids), "delivered": len(deliveries), "held": len(held),
                      "guardian_copies": len(policy["guardian_copies_added"]),
                      "held_reasons": sorted({h["reason"] for h in held}),
                      "minors": len(applied), **sender, **told_count},
        )
    return {"deliveries": deliveries, "held": held, "policy": policy}


async def delivery_policy_record(db: Any, *, recipient_user_ids: Iterable[Any], source: Dict[str, Any],
                                 actor_user: Optional[Dict[str, Any]] = None, request: Any = None
                                 ) -> Dict[str, Dict[str, Any]]:
    """The evidence stored on a message or group-messaging record: what
    delivery on each channel would do today. Nothing is sent."""
    ids = list(recipient_user_ids)
    out: Dict[str, Dict[str, Any]] = {}
    for channel in DELIVERY_CHANNELS:
        result = await resolve_delivery_recipients(db, channel=channel, recipient_user_ids=ids, source=source,
                                                   actor_user=actor_user, request=request)
        out[channel] = result["policy"]
    return out
