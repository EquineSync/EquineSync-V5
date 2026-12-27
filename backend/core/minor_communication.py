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
from core.minor_safety import (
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
    load_guardian_minor_authority_rows,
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


async def _student_from_profile_id(db: Any, *, barn_id: str, student_id: Any) -> Optional[Dict[str, Any]]:
    sid = str(student_id or "").strip()
    if not sid:
        return None
    return await _age_source(db, STUDENT_PROFILE_COLLECTION, {"id": sid, "barn_id": barn_id})


async def _student_from_rider_row(db: Any, *, barn_id: str, rider: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    if not rider:
        return None
    if rider.get("student_profile_id"):
        linked = await _student_from_profile_id(db, barn_id=barn_id, student_id=rider["student_profile_id"])
        if linked:
            return linked
        return {
            "id": rider["student_profile_id"],
            "barn_id": rider.get("barn_id") or barn_id,
            "minor_status": MINOR_STATUS_UNKNOWN,
        }
    minor_status = normalize_minor_status(rider.get("minor_status") or MINOR_STATUS_UNKNOWN)
    if minor_status == MINOR_STATUS_UNKNOWN and rider.get("age") is not None:
        minor_status = _minor_status_from_age(rider.get("age"))
    student = {
        "id": f"rider:{rider.get('id')}",
        "barn_id": rider.get("barn_id") or barn_id,
        "birthdate": rider.get("birthdate"),
        "minor_status": minor_status,
    }
    student["minor_status"] = minor_status_for_student(student)
    return student


def _remember_student(students: list[Dict[str, Any]], seen: set[str], student: Optional[Dict[str, Any]]) -> None:
    if not student:
        return
    student_id = str(student.get("id") or "").strip()
    if student_id and student_id not in seen:
        students.append(student)
        seen.add(student_id)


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
    and minor students require an active guardian. Adult students do not.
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
    required_guardian_ids = _active_guardian_ids(relevant_links)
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
    return minor_communication_gate(
        actor_user=actor_user,
        message=message,
        students=[student],
        guardian_links=links,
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

    Order: the user account's own minor status or birthdate (issue-login and
    rider sign-up write them); then the student profile linked to the user
    id in any barn (``linked_user_id`` is what issue-login writes); then a
    rider row in any barn. ``barn_id`` is the sender's barn and is only a
    fallback for a stand-in that has no barn of its own. A rider account
    with none of these is unknown age (FF-04-R008). Any other id with no
    user, profile or rider anywhere is an adult by the 6 Sep account rule
    and is not listed.
    """
    user_row = await _age_source(db, "users", {"id": user_id})
    if user_row and (user_row.get("minor_status") or user_row.get("birthdate")):
        linked = None
        if user_row.get("student_profile_id"):
            linked = await _age_source(db, STUDENT_PROFILE_COLLECTION, {"id": str(user_row["student_profile_id"])})
        # FF-04-R008: an age the account holds for itself (a rider may record
        # their own) never hides a minor the barn has recorded elsewhere.
        recorded = await _recorded_student_for_user(db, barn_id=barn_id, user_id=user_id)
        if recorded and minor_status_for_student(recorded) in (MINOR_STATUS_UNDER_13, MINOR_STATUS_MINOR_13_TO_17) \
                and (not linked or _stricter(minor_status_for_student(linked), minor_status_for_student(recorded))
                     != minor_status_for_student(linked)):
            linked = recorded
        student = dict(linked) if linked else {
            "id": str(user_row.get("student_profile_id") or ""),
            "barn_id": user_row.get("barn_id") or barn_id,
        }
        # The account's own status never loosens a linked profile's; the
        # stricter of the two wins through minor_status_for_student.
        student["minor_status"] = _stricter(student.get("minor_status"), user_row.get("minor_status"))
        student["birthdate"] = student.get("birthdate") or user_row.get("birthdate")
        return student
    if user_row and user_row.get("student_profile_id"):
        linked = await _age_source(db, STUDENT_PROFILE_COLLECTION, {"id": str(user_row["student_profile_id"])})
        if linked:
            return linked
    recorded = await _recorded_student_for_user(db, barn_id=barn_id, user_id=user_id)
    if recorded:
        return recorded
    # FF-04-R008: a rider account with no age anywhere (an invited rider
    # records none) is unknown age, so guardian-only, never a direct adult.
    if user_row and str(user_row.get("role") or "").strip().lower() == "rider":
        return {"id": "", "barn_id": user_row.get("barn_id") or barn_id, "minor_status": MINOR_STATUS_UNKNOWN}
    return None


async def _recorded_student_for_user(db: Any, *, barn_id: str, user_id: str) -> Optional[Dict[str, Any]]:
    """A student profile or rider row the barn keeps that names this user."""
    for field in _STUDENT_USER_FIELDS:
        student = await _age_source(db, STUDENT_PROFILE_COLLECTION, {field: user_id})
        if student:
            return student
    for field in _RIDER_USER_FIELDS:
        rider = await _age_source(db, "riders", {field: user_id})
        if rider:
            return await _student_from_rider_row(db, barn_id=rider.get("barn_id") or barn_id, rider=rider)
    return None


async def barn_records_age_for(db: Any, user: Dict[str, Any]) -> bool:
    """FF-04-R008: whether a barn record (a linked student profile or rider
    row) speaks for this account's age. A rider may record their own date of
    birth only when none does; otherwise the barn corrects it."""
    if user.get("student_profile_id"):
        if await _find_one(db[STUDENT_PROFILE_COLLECTION], {"id": str(user["student_profile_id"])}, {"_id": 0, "id": 1}):
            return True
    return bool(await _recorded_student_for_user(db, barn_id=str(user.get("barn_id") or ""), user_id=str(user.get("id") or "")))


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


async def resolve_minor_recipients(db: Any, *, barn_id: str, user_ids: Iterable[Any]) -> List[Dict[str, Any]]:
    """For every user id that belongs to a minor (or an unknown-age student):
    the rule that applies and the active guardians who stand in or are
    copied. Adults and unknown user ids are not listed. The recipient is
    classified from their own records in any barn (C2, FD-2026-09-20-02/03);
    ``barn_id`` is the sender's barn, used only as a last-resort stand-in."""
    out: List[Dict[str, Any]] = []
    for uid in _clean_ids(user_ids):
        student = await _student_for_user(db, barn_id=barn_id, user_id=uid)
        if not student:
            continue
        status = minor_status_for_student(student)
        rule = recipient_rule_for(status)
        if rule == RULE_DIRECT:
            continue
        out.append(await _guardians_item(db, barn_id=barn_id, user_id=uid, student=student, status=status, rule=rule))
    return out


async def _guardians_item(db: Any, *, barn_id: str, user_id: str, student: Dict[str, Any], status: str,
                          rule: str) -> Dict[str, Any]:
    """One person's item: their student profile and the guardians who stand in for them."""
    links, _consents = await load_guardian_minor_authority_rows(
        db, barn_id=student.get("barn_id") or barn_id, student_profile_ids=[student.get("id")],
        workflow=WORKFLOW_MESSAGING,
    )
    # FF-04-R009: an active link is not enough; a guardian whose own
    # account is ended, suspended or otherwise not current does not stand
    # in or get copied. With none left, the recipient rule holds the
    # delivery rather than reaching the minor.
    guardians = await without_terminated_principals(db, _active_guardian_ids(links))
    # G1 WS-E (HLF-115): a guardian who is the subject of an open protected
    # report naming this student is not copied on messages to the student.
    from core.safeguarding import guardian_notice_exceptions
    excluded = await guardian_notice_exceptions(db, str(student.get("id") or ""))
    withheld = [g for g in guardians if g in excluded]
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
    same rules (an active link, a current account, not withheld by a protected report).

    Guardian access doesn't end at 18 (the owner, 21 Dec 2026; the lead on #1672, 7907057020), so the places a guardian
    acts or reads for a ward read this list beside the minors'. It ends once the rider takes over the billing, for each
    guardian who then pays nothing for them (core.rider_billing.guardian_stops). Never message routing: an adult's
    messages go to them alone. Minors, unknown ages and anyone with no link at all are not listed: an unknown age
    stays on the minors' list.
    A link that has ended still lists the adult, with no guardian for it, as resolve_minor_recipients lists a minor;
    each caller then checks a guardian's own link. For people resolve_minor_recipients doesn't list: the profile's own
    age decides here, and the stricter reading of a person's other records is that function's."""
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
                                     rule=RULE_DIRECT)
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
    """The student profile behind a person, in the order _student_for_user reads one (the profile their account names,
    then one that names them, then a rider row's), whatever age the account records for itself: an adult's account
    often holds its own age and names no profile."""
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
