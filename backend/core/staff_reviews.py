"""Staff job-performance reviews (FF-22-R010), behind FACILITY_FEATURES=staff_reviews.

Founder, 1 Nov 2026 ~19:05Z (in Training's session): "staff should have their own review
options for job performance. No numbers but on a exceeding expectations, meeting
expectations, improvement needed, or does not apply". Founder answers, 2 Nov 06:10Z (in the
lead session, C25): "These would be for employee performance review, and would only be
viewable by staff is the staff member's boss decides they are viewable by staff. The staff
member's superior or supervisor is who writes the review. They should fit the crietera of a
typically employee review. overall rating can have a does not apply. The staff members
supervisor may make comments, but staff being reviewed does not need a comment sections.
Former staff does not need to retain access to these employee performance reviews."

* Who writes: the staff member's superiors. The barn owner and an admin are superiors of
  everyone in the barn; a barn manager of every trainer, groom and working student there (C44);
  anyone else only of the staff barn management names them supervisor of (``staff_supervisors``,
  one reporting line per person per barn). Nobody reviews themselves.
* A review covers a period and rates the person overall and on each of AREAS, each rating one
  of RATINGS. Ratings are words, never numbers: nothing here scores, averages, counts or ranks
  them, and lists are ordered by date only.
* A draft is its author's to edit, share or discard. A shared review is never changed; a
  correction is a new review that replaces it (``supersedes``). The person reviewed sees a
  shared review only once a superior marks it visible to them, and only while they work here.
* Reviews stay with the barn. They are read only here: no owner-facing page, report, export,
  search, AI context or message reads these collections (pinned by tests).
"""
from __future__ import annotations

import logging
import uuid
from datetime import date, datetime, timezone
from typing import Any, Dict, List, Optional

from fastapi import HTTPException

from core import facility_features

logger = logging.getLogger(__name__)

FEATURE = "staff_reviews"
COLLECTION = "staff_reviews"
LINES = "staff_supervisors"
RATINGS = {
    "exceeding_expectations": "Exceeding expectations",
    "meeting_expectations": "Meeting expectations",
    "improvement_needed": "Improvement needed",
    "does_not_apply": "Does not apply",
}
# The criteria of a typical employee review (founder, 2 Nov).
AREAS = {
    "job_knowledge": "Job knowledge and skills",
    "quality": "Quality of work",
    "reliability": "Reliability, attendance and punctuality",
    "horse_care_safety": "Horse care and safety",
    "communication": "Communication and teamwork",
    "initiative": "Initiative",
    "procedures": "Following barn procedures",
}
REVIEWED_ROLES = frozenset({"barn_manager", "trainer", "groom", "working_student"})
# Superiors of everyone in the barn (founder, 2 Nov: "the staff member's superior").
SUPERIOR_ROLES = frozenset({"admin", "barn_owner"})
# Founder, 2 Nov ~12:59Z (C44): a barn manager is a superior of every non-manager staff member in their barn,
# with no supervisor line needed. A barn manager is still reviewed only by the owner, an admin or their
# assigned supervisor. Showing, hiding and replacing someone else's review stay with the owner and admins.
MANAGER_REVIEWS_ROLES = frozenset({"trainer", "groom", "working_student"})
# Who may be named someone's supervisor, and who names them (barn management).
SUPERVISOR_ROLES = frozenset({"admin", "barn_owner", "barn_manager", "trainer", "groom"})
LINE_SETTER_ROLES = frozenset({"admin", "barn_owner", "barn_manager"})
OVERALL_ALLOWS_DOES_NOT_APPLY = True   # founder, 2 Nov
SUPERVISOR_COMMENT = True              # the supervisor may comment; the person reviewed has no comment section
VISIBLE_TO_EMPLOYEE_BY_DEFAULT = False  # the supervisor decides, per review
FORMER_STAFF_READ = False              # former staff keep no access
# No download, print or export of reviews is built (C25 Q6 unanswered; none in v1).
COMMENT_MAX = 2000
LIMIT = 200
DRAFT, SHARED, SUPERSEDED, DISCARDED = "draft", "shared", "superseded", "discarded"
NOTICE = "staff_review.visible"


def enabled() -> bool:
    return facility_features.enabled(FEATURE)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


async def _here(db, barn_id: str, user_id: Any) -> Optional[Dict[str, Any]]:
    """This person as a current member of the barn, with the role they hold here."""
    from core.facility_maintenance import barn_principal
    return await barn_principal(db, barn_id, user_id)


async def _line(db, barn_id: str, user_id: str) -> Optional[Dict[str, Any]]:
    return await db[LINES].find_one({"barn_id": barn_id, "user_id": user_id}, {"_id": 0})


async def _supervisor_id(db, barn_id: str, user_id: str) -> Optional[str]:
    return ((await _line(db, barn_id, user_id)) or {}).get("supervisor_user_id")


async def _may_review(db, barn_id: str, actor: Dict[str, Any], subject: Dict[str, Any]) -> bool:
    """A current superior of this current staff member, never themselves."""
    if not actor or not subject or actor["id"] == subject["id"] or subject.get("role") not in REVIEWED_ROLES:
        return False
    if actor.get("role") in SUPERIOR_ROLES:
        return True
    if actor.get("role") == "barn_manager" and subject.get("role") in MANAGER_REVIEWS_ROLES:
        return True
    return actor.get("role") in SUPERVISOR_ROLES and await _supervisor_id(db, barn_id, subject["id"]) == actor["id"]


async def _actor(db, barn_id: str, user: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    return await _here(db, barn_id, (user or {}).get("id"))


async def _current_staff(db, barn_id: str) -> List[Dict[str, Any]]:
    """Everyone who currently holds a reviewed role here (home barn or an active membership). Read in full:
    a cap here would silently leave staff out of the picker, the supervisor lines and a manager's list."""
    from core.tenancy import PRIMARY_BARN_ID
    home = [{"barn_id": barn_id}] + ([{"barn_id": {"$in": [None, ""]}}] if barn_id == PRIMARY_BARN_ID else [])
    ids = [r["id"] for r in await db.users.find({"$or": home, "role": {"$in": sorted(REVIEWED_ROLES | SUPERVISOR_ROLES)}},
                                                 {"_id": 0, "id": 1}).to_list(None) if r.get("id")]
    ids += [r["user_id"] for r in await db.account_memberships.find(
        {"$or": [{"barn_id": barn_id}, {"account_id": barn_id}], "membership_status": "active", "account_type": "facility",
         "role": {"$in": sorted(REVIEWED_ROLES | SUPERVISOR_ROLES)}}, {"_id": 0, "user_id": 1}).to_list(None) if r.get("user_id")]
    from core.facility_maintenance import barn_principals  # barn_principal's rules, two queries for the whole barn
    people = await barn_principals(db, barn_id, ids)
    return sorted(people.values(), key=lambda p: (p["name"].lower(), p["id"]))


async def capabilities(db, barn_id: str, user: Dict[str, Any]) -> Dict[str, Any]:
    on = enabled()
    actor = await _actor(db, barn_id, user) if on else None
    role = (actor or {}).get("role")
    can_write = bool(actor) and (role in SUPERIOR_ROLES or role == "barn_manager" or (role in SUPERVISOR_ROLES and bool(
        await db[LINES].find_one({"barn_id": barn_id, "supervisor_user_id": actor["id"]}, {"_id": 1}))))
    return {
        "enabled": on,
        "can_write": can_write,
        "can_set_supervisors": bool(actor) and role in LINE_SETTER_ROLES,
        "can_read_own": bool(actor) and role in REVIEWED_ROLES,
        "ratings": [{"value": k, "label": v} for k, v in RATINGS.items()] if on else [],
        "areas": [{"key": k, "label": v} for k, v in AREAS.items()] if on else [],
        "overall_allows_does_not_apply": OVERALL_ALLOWS_DOES_NOT_APPLY,
        "comment": SUPERVISOR_COMMENT,
        "comment_max": COMMENT_MAX,
    }


# --- reporting lines ---------------------------------------------------------------

async def lines(db, barn_id: str, user: Dict[str, Any]) -> Dict[str, Any]:
    """Barn management: each current staff member's supervisor, and who could be one."""
    actor = await _actor(db, barn_id, user)
    if not actor or actor["role"] not in LINE_SETTER_ROLES:
        raise HTTPException(403, "Only barn management sets who supervises whom.")
    people = await _current_staff(db, barn_id)
    names = {p["id"]: p["name"] for p in people if p["role"] in SUPERVISOR_ROLES}  # who can supervise now
    rows = {r["user_id"]: r for r in await db[LINES].find({"barn_id": barn_id}, {"_id": 0}).to_list(None)}
    staff = []
    for p in people:
        if p["role"] not in REVIEWED_ROLES:
            continue
        row = rows.get(p["id"]) or {}
        sup = row.get("supervisor_user_id")
        staff.append({"user_id": p["id"], "name": p["name"], "role": p["role"], "version": row.get("version", 0),
                      "supervisor_user_id": sup if sup in names else None, "supervisor_name": names.get(sup),
                      "can_change": _may_set_line(actor, p, row, sup in names)})
    return {"staff": staff, "supervisors": [{"user_id": p["id"], "name": p["name"], "role": p["role"]}
                                            for p in people if p["role"] in SUPERVISOR_ROLES]}


def _may_set_line(actor: Dict[str, Any], person: Dict[str, Any], row: Dict[str, Any], supervisor_current: bool) -> bool:
    """Barn management sets lines, but not their own, and only the owner or an admin sets a barn
    manager's line or changes a line the owner or an admin set (while its supervisor still works here)."""
    if person["id"] == actor["id"]:
        return False
    if actor["role"] in SUPERIOR_ROLES:
        return True
    owner_named = row.get("set_by_role") in SUPERIOR_ROLES and row.get("supervisor_user_id") is not None and supervisor_current
    return person["role"] != "barn_manager" and not owner_named


async def set_line(db, barn_id: str, user: Dict[str, Any], staff_user_id: str, body: Dict[str, Any]) -> Dict[str, Any]:
    actor = await _actor(db, barn_id, user)
    if not actor or actor["role"] not in LINE_SETTER_ROLES:
        raise HTTPException(403, "Only barn management sets who supervises whom.")
    person = await _here(db, barn_id, staff_user_id)
    if not person or person["role"] not in REVIEWED_ROLES:
        raise HTTPException(422, "Choose a current staff member of this barn.")
    row = await _line(db, barn_id, person["id"]) or {}
    named = await _here(db, barn_id, row["supervisor_user_id"]) if row.get("supervisor_user_id") else None
    if not _may_set_line(actor, person, row, bool(named) and named["role"] in SUPERVISOR_ROLES):
        raise HTTPException(403, "Only the barn owner changes this person's supervisor.")
    sup_id = body.get("supervisor_user_id")
    if sup_id is not None:
        sup = await _here(db, barn_id, sup_id)
        if not sup or sup["role"] not in SUPERVISOR_ROLES or sup["id"] == person["id"]:
            raise HTTPException(422, "Choose a current member of barn staff or management as supervisor.")
    if body.get("version") != row.get("version", 0):
        raise _changed("Someone changed this person's supervisor. Reload and try again.")
    doc = {"barn_id": barn_id, "user_id": person["id"], "supervisor_user_id": sup_id, "version": row.get("version", 0) + 1,
           "set_by_user_id": actor["id"], "set_by_role": actor["role"], "set_at": _now()}
    await db[LINES].create_index([("barn_id", 1), ("user_id", 1)], unique=True, name="staff_supervisors_person")
    from pymongo.errors import DuplicateKeyError
    try:
        if row:
            done = await db[LINES].update_one({"barn_id": barn_id, "user_id": person["id"], "version": row["version"]}, {"$set": doc})
            if not done.matched_count:
                raise _changed("Someone changed this person's supervisor. Reload and try again.")
        else:
            await db[LINES].insert_one(dict(doc))
    except DuplicateKeyError:
        raise _changed("Someone changed this person's supervisor. Reload and try again.")
    return {"user_id": person["id"], "supervisor_user_id": sup_id, "version": doc["version"],
            "previous_supervisor_user_id": row.get("supervisor_user_id")}


# --- reviews -----------------------------------------------------------------------

async def _writer_for(db, barn_id: str, user: Dict[str, Any], subject_user_id: Any) -> Dict[str, Any]:
    """The reviewed person, when this user may review them now."""
    if not isinstance(subject_user_id, str) or not subject_user_id:
        raise HTTPException(422, "Choose the staff member this review is for.")
    actor = await _actor(db, barn_id, user)
    if actor and subject_user_id == actor["id"]:
        raise HTTPException(403, "You cannot review yourself.")
    person = await _here(db, barn_id, subject_user_id)
    if not person or person.get("role") not in REVIEWED_ROLES:
        raise HTTPException(422, "Choose a current staff member of this barn.")
    if not await _may_review(db, barn_id, actor, person):
        raise HTTPException(403, "Only this person's supervisor, a barn manager (for non-manager staff), the barn owner or an admin reviews them.")
    return person


def _day(value: Any, field: str) -> str:
    try:
        return date.fromisoformat(str(value)).isoformat()
    except (TypeError, ValueError):
        raise HTTPException(422, f"{field} must be a date (YYYY-MM-DD).")


def _content(body: Dict[str, Any]) -> Dict[str, Any]:
    """The review's own fields, checked: words from RATINGS only, never numbers."""
    start, end = _day(body.get("period_start"), "period_start"), _day(body.get("period_end"), "period_end")
    if end < start:
        raise HTTPException(422, "The period cannot end before it starts.")
    overall = body.get("overall")
    allowed = set(RATINGS) - (set() if OVERALL_ALLOWS_DOES_NOT_APPLY else {"does_not_apply"})
    if not isinstance(overall, str) or overall not in allowed:
        raise HTTPException(422, "Choose an overall rating: " + ", ".join(RATINGS[k] for k in RATINGS if k in allowed) + ".")
    areas = body.get("areas")
    if not isinstance(areas, dict) or set(areas) != set(AREAS) or any(
            not isinstance(v, str) or v not in RATINGS for v in areas.values()):
        raise HTTPException(422, "Rate every area (" + ", ".join(AREAS.values()) + "); \"Does not apply\" is allowed.")
    comment = body.get("comment")
    if comment is None or not SUPERVISOR_COMMENT:
        comment = ""
    if not isinstance(comment, str) or len(comment.strip()) > COMMENT_MAX:
        raise HTTPException(422, f"The comment is limited to {COMMENT_MAX} characters.")
    return {"period_start": start, "period_end": end, "overall": overall,
            "areas": {k: areas[k] for k in AREAS}, "comment": comment.strip()}


def _view(row: Dict[str, Any], *, for_subject: bool = False) -> Dict[str, Any]:
    keys = ["id", "subject_user_id", "subject_name", "author_name", "period_start", "period_end", "overall",
            "areas", "comment", "state", "shared_at"]
    if not for_subject:
        keys += ["version", "author_user_id", "supersedes", "superseded_by", "visible_to_employee", "created_at", "updated_at"]
    out = {k: row.get(k) for k in keys}
    out["overall_label"] = RATINGS.get(row.get("overall"))
    out["area_labels"] = {k: RATINGS.get(v) for k, v in (row.get("areas") or {}).items()}
    return out


async def _row(db, barn_id: str, review_id: str) -> Dict[str, Any]:
    row = await db[COLLECTION].find_one({"barn_id": barn_id, "id": review_id, "state": {"$ne": DISCARDED}}, {"_id": 0})
    if not row:
        raise HTTPException(404, "Review not found.")
    return row


async def _replaceable(db, barn_id: str, user: Dict[str, Any], subject_user_id: str, review_id: Any) -> Dict[str, Any]:
    """A shared review of the same person that this user may replace: its author's, or any for the
    barn owner or an admin. Replacing hides the old review, so it follows the same rule as showing
    or hiding one (set_visibility)."""
    if not isinstance(review_id, str) or not review_id:
        raise HTTPException(422, "supersedes names the review this one replaces.")
    old = await db[COLLECTION].find_one({"barn_id": barn_id, "id": review_id}, {"_id": 0})
    if not old or old.get("subject_user_id") != subject_user_id or old.get("state") != SHARED:
        raise HTTPException(409, "Only a shared review of the same staff member can be replaced.")
    actor = await _actor(db, barn_id, user)
    if not actor or (old.get("author_user_id") != actor["id"] and actor["role"] not in SUPERIOR_ROLES):
        raise HTTPException(403, "Only the review's author, the barn owner or an admin can replace it.")
    return old


def _changed(message: str) -> HTTPException:
    return HTTPException(409, {"code": "review_changed", "message": message})


async def ensure_indexes(db) -> None:
    await db[COLLECTION].create_index([("barn_id", 1), ("id", 1)], unique=True, name="staff_reviews_id")
    await db[COLLECTION].create_index([("barn_id", 1), ("subject_user_id", 1), ("shared_at", -1)],
                                      name="staff_reviews_subject")


async def staff(db, barn_id: str, user: Dict[str, Any]) -> List[Dict[str, Any]]:
    """The current staff this user may review."""
    actor = await _actor(db, barn_id, user)
    out = []
    for person in await _current_staff(db, barn_id):
        if await _may_review(db, barn_id, actor, person):
            out.append({"user_id": person["id"], "name": person["name"], "role": person["role"]})
    return out


async def list_reviews(db, barn_id: str, user: Dict[str, Any], subject_user_id: Optional[str] = None) -> Dict[str, Any]:
    """The reviews of the people this user reviews now (for a barn manager, every non-manager staff member
    here as well as anyone they supervise), newest first. A draft shows only to
    its author and to the barn owner or an admin. A former staff member's reviews stay with the
    barn, read by the barn owner and admins. Returns the reviews and whether the list stopped at LIMIT."""
    actor = await _actor(db, barn_id, user)
    if not actor or (actor["role"] not in SUPERIOR_ROLES and actor["role"] != "barn_manager" and not (
            actor["role"] in SUPERVISOR_ROLES and await db[LINES].find_one({"barn_id": barn_id, "supervisor_user_id": actor["id"]}, {"_id": 1}))):
        raise HTTPException(403, "Only a supervisor reads job-performance reviews.")
    superior = actor["role"] in SUPERIOR_ROLES
    query: Dict[str, Any] = {"barn_id": barn_id, "state": {"$ne": DISCARDED}}
    if not superior:  # only the people this supervisor has, and only their own drafts
        supervised = [r["user_id"] for r in await db[LINES].find(
            {"barn_id": barn_id, "supervisor_user_id": actor["id"]}, {"_id": 0, "user_id": 1}).to_list(None)]
        if actor["role"] == "barn_manager":  # and every current non-manager staff member here (C44)
            supervised += [p["id"] for p in await _current_staff(db, barn_id) if p["role"] in MANAGER_REVIEWS_ROLES]
        query["subject_user_id"] = {"$in": sorted(set(supervised))}
        query["$or"] = [{"state": {"$ne": DRAFT}}, {"author_user_id": actor["id"]}]
    if subject_user_id:
        if not superior and str(subject_user_id) not in query["subject_user_id"]["$in"]:
            return {"reviews": [], "truncated": False}
        query["subject_user_id"] = str(subject_user_id)
    rows = await db[COLLECTION].find(query, {"_id": 0}).sort([("updated_at", -1), ("id", 1)]).to_list(LIMIT + 1)
    truncated, rows = len(rows) > LIMIT, rows[:LIMIT]
    allowed: Dict[str, bool] = {}
    out = []
    for row in rows:
        sid = row["subject_user_id"]
        if sid not in allowed:
            subject = await _here(db, barn_id, sid)
            allowed[sid] = (superior and sid != actor["id"]) or await _may_review(db, barn_id, actor, subject)
        if not allowed[sid] or (row["state"] == DRAFT and row["author_user_id"] != actor["id"] and not superior):
            continue
        out.append({**_view(row), "can_set_visibility": superior or row.get("author_user_id") == actor["id"]})
    return {"reviews": out, "truncated": truncated}


async def mine(db, barn_id: str, user: Dict[str, Any]) -> List[Dict[str, Any]]:
    """The staff member's own reviews their supervisor made visible, while they work here."""
    actor = await _actor(db, barn_id, user)
    if not actor or (not FORMER_STAFF_READ and actor["role"] not in REVIEWED_ROLES):
        raise HTTPException(403, "Job-performance reviews are shown to current staff only.")
    rows = await db[COLLECTION].find({"barn_id": barn_id, "subject_user_id": actor["id"], "state": SHARED,
                                      "visible_to_employee": True},
                                     {"_id": 0}).sort([("shared_at", -1), ("id", 1)]).to_list(LIMIT)
    return [_view(r, for_subject=True) for r in rows]


async def create(db, barn_id: str, user: Dict[str, Any], body: Dict[str, Any]) -> Dict[str, Any]:
    person = await _writer_for(db, barn_id, user, body.get("subject_user_id"))
    content = _content(body)
    supersedes = None
    if body.get("supersedes") is not None:
        supersedes = (await _replaceable(db, barn_id, user, person["id"], body.get("supersedes")))["id"]
    author = await _actor(db, barn_id, user)
    now = _now()
    row = {"id": f"srv_{uuid.uuid4().hex}", "barn_id": barn_id, "version": 1, "state": DRAFT,
           "subject_user_id": person["id"], "subject_name": person["name"],
           "author_user_id": author["id"], "author_name": author["name"],
           **content, "supersedes": supersedes, "superseded_by": None,
           "visible_to_employee": VISIBLE_TO_EMPLOYEE_BY_DEFAULT,
           "created_at": now, "updated_at": now, "shared_at": None}
    await ensure_indexes(db)
    await db[COLLECTION].insert_one(dict(row))
    return _view(row)


async def _own_draft(db, barn_id: str, user: Dict[str, Any], review_id: str, version: Any,
                     subject_left_ok: bool = False) -> Dict[str, Any]:
    row = await _row(db, barn_id, review_id)
    actor = await _actor(db, barn_id, user)
    subject = await _here(db, barn_id, row["subject_user_id"])
    left = not subject or subject.get("role") not in REVIEWED_ROLES
    # Discarding a draft about someone who has left: its author, or the barn owner or an admin.
    if subject_left_ok and left and actor and (row.get("author_user_id") == actor["id"] or actor["role"] in SUPERIOR_ROLES):
        pass
    elif row.get("author_user_id") != (user or {}).get("id"):
        raise HTTPException(403, "Only the person who wrote this draft can change it.")
    if row.get("state") != DRAFT:
        raise HTTPException(409, "A shared review can't be changed. Write a new review that replaces it.")
    if not (subject_left_ok and left):
        await _writer_for(db, barn_id, user, row["subject_user_id"])  # still this person's superior
    if version != row.get("version"):
        raise _changed("This draft changed since you opened it. Reload it and try again.")
    return row


async def update(db, barn_id: str, user: Dict[str, Any], review_id: str, body: Dict[str, Any]) -> Dict[str, Any]:
    row = await _own_draft(db, barn_id, user, review_id, body.get("version"))
    content = _content(body)
    supersedes = row.get("supersedes")
    if "supersedes" in body:
        supersedes = None if body.get("supersedes") is None else (
            await _replaceable(db, barn_id, user, row["subject_user_id"], body.get("supersedes")))["id"]
    changes = {**content, "supersedes": supersedes, "updated_at": _now(), "version": row["version"] + 1}
    done = await db[COLLECTION].update_one({"barn_id": barn_id, "id": review_id, "state": DRAFT, "version": row["version"]},
                                           {"$set": changes})
    if not done.matched_count:
        raise _changed("This draft changed since you opened it. Reload it and try again.")
    return _view({**row, **changes})


async def discard(db, barn_id: str, user: Dict[str, Any], review_id: str, body: Dict[str, Any]) -> Dict[str, Any]:
    row = await _own_draft(db, barn_id, user, review_id, body.get("version"), subject_left_ok=True)
    done = await db[COLLECTION].update_one({"barn_id": barn_id, "id": review_id, "state": DRAFT, "version": row["version"]},
                                           {"$set": {"state": DISCARDED, "updated_at": _now(), "version": row["version"] + 1}})
    if not done.matched_count:
        raise _changed("This draft changed since you opened it. Reload it and try again.")
    return {"id": review_id, "subject_user_id": row["subject_user_id"], "state": DISCARDED}


async def share(db, barn_id: str, user: Dict[str, Any], review_id: str, body: Dict[str, Any]) -> Dict[str, Any]:
    """Share a draft into the barn's record. It stays hidden from the person reviewed until a
    superior makes it visible. A replacing review marks the old one replaced first, so two
    corrections can never both replace the same review."""
    row = await _own_draft(db, barn_id, user, review_id, body.get("version"))
    now = _now()
    old_id = row.get("supersedes")
    if old_id:
        await _replaceable(db, barn_id, user, row["subject_user_id"], old_id)
        claimed = await db[COLLECTION].update_one(
            {"barn_id": barn_id, "id": old_id, "state": SHARED, "superseded_by": None},
            {"$set": {"state": SUPERSEDED, "superseded_by": review_id, "updated_at": now}, "$inc": {"version": 1}})
        if not claimed.matched_count:
            raise _changed("That review was already replaced.")
    done = await db[COLLECTION].update_one(
        {"barn_id": barn_id, "id": review_id, "state": DRAFT, "version": row["version"]},
        {"$set": {"state": SHARED, "shared_at": now, "updated_at": now, "version": row["version"] + 1}})
    if not done.matched_count:
        if old_id:  # put the old review back: this one was not shared
            await db[COLLECTION].update_one(
                {"barn_id": barn_id, "id": old_id, "state": SUPERSEDED, "superseded_by": review_id},
                {"$set": {"state": SHARED, "superseded_by": None, "updated_at": _now()}, "$inc": {"version": 1}})
        raise _changed("This draft changed since you opened it. Reload it and try again.")
    if old_id:
        await clear_notices(db, barn_id, review_id=old_id)
    return _view({**row, "state": SHARED, "shared_at": now, "updated_at": now, "version": row["version"] + 1})


async def set_visibility(db, barn_id: str, user: Dict[str, Any], review_id: str, body: Dict[str, Any]) -> Dict[str, Any]:
    """A superior decides whether the person reviewed sees this shared review."""
    row = await _row(db, barn_id, review_id)
    visible = body.get("visible")
    if not isinstance(visible, bool):
        raise HTTPException(422, "visible is true or false.")
    await _writer_for(db, barn_id, user, row["subject_user_id"])
    actor = await _actor(db, barn_id, user)
    if row.get("author_user_id") != actor["id"] and actor["role"] not in SUPERIOR_ROLES:
        raise HTTPException(403, "Only the review's author, the barn owner or an admin decides whether it is shown.")
    if row.get("state") != SHARED:
        raise HTTPException(409, "Only a shared review can be shown to the person reviewed.")
    if body.get("version") != row.get("version"):
        raise _changed("This review changed since you opened it. Reload it and try again.")
    now = _now()
    changes = {"visible_to_employee": visible, "visibility_changed_by_user_id": user["id"], "visibility_changed_at": now,
               "updated_at": now, "version": row["version"] + 1}
    done = await db[COLLECTION].update_one({"barn_id": barn_id, "id": review_id, "state": SHARED, "version": row["version"]},
                                           {"$set": changes})
    if not done.matched_count:
        raise _changed("This review changed since you opened it. Reload it and try again.")
    view = _view({**row, **changes})
    if visible and not row.get("visible_to_employee"):
        view["notice"] = await _notify(db, {**row, **changes})
    elif not visible:
        await clear_notices(db, barn_id, review_id=review_id)
    return view


async def _notify(db, row: Dict[str, Any]) -> str:
    """Tell the staff member a review is visible to them, without its ratings. Reported, never raised:
    "delivered" (their own row), "guardian_copies" (only their guardians got it: founder C47 and C78, a minor staff
    member), "held" (a minor, or someone whose age is recorded as unknown, with no guardian who may receive it: nobody got
    it) or "failed"."""
    nid = f"staff_review_visible:{row['id']}:{row['version']}"
    ts = _now()
    try:
        from core import in_app_notices  # C47: the one in-app notice writer (call time)
        written = await in_app_notices.update_one(db, {"_id": nid}, {"$setOnInsert": {
            "id": nid, "user_id": row["subject_user_id"], "barn_id": row["barn_id"], "event_id": row["id"], "event_type": NOTICE,
            "category": "staff_reviews", "title": "A job-performance review was shared with you",
            "summary": f"Covering {row['period_start']} to {row['period_end']}.",
            "occurred_at": ts, "read_at": None, "created_at": ts}}, upsert=True)
        routed = in_app_notices.outcome(written)
        return {in_app_notices.HELD: "held", in_app_notices.GUARDIAN_ONLY: "guardian_copies"}.get(routed, "delivered")
    except Exception:
        return "failed"


async def clear_notices(db, barn_id: str, *, review_id: Optional[str] = None, user_id: Optional[str] = None) -> int:
    """Remove "review shared with you" bell notices that no longer point at a review the person may
    read: the review was hidden or replaced, or the person left (staff_offboarding_apply). A person's
    notices include the copies their guardians got (C47: ``guardian_copy_for`` names them)."""
    query: Dict[str, Any] = {"barn_id": barn_id, "event_type": NOTICE}
    if review_id:
        query["event_id"] = review_id
    if user_id:
        query["$or"] = [{"user_id": user_id}, {"guardian_copy_for": user_id}]
    if len(query) == 2:
        return 0
    try:  # the change that made the notice stale has already happened; a lost cleanup is logged, not raised
        return (await db.notifications.delete_many(query)).deleted_count
    except Exception:
        logger.exception("staff review notice cleanup failed in %s", barn_id)
        return 0
