"""Facility maintenance: reported problems, the work list and work visits (FF-20).

Behind ``FACILITY_FEATURES=maintenance`` (see ``core/facility_features.py``).
This module is the canonical owner of a maintenance issue: one record per
reported problem, with its own id, version and history. Nothing else writes
these collections.

What an issue keeps apart, because the people who rely on it need them apart:

* **The report** (target, description, when it was seen, when it was entered,
  who reported it, whether the reporter flagged a possible hazard) is stored
  once and never edited. Corrections are new history entries.
* **Routing and assignment.** A new issue goes to the team configured as
  responsible for its target, else the barn's default team, else it stays
  visibly *Unassigned* with ``setup_needed``. Being routed to a team is not
  being assigned: ``assigned`` needs a named current staff member.
* **Work states.** reported -> assigned or in progress; in progress <->
  awaiting parts; any open state -> resolved (needs the work performed, who
  did it, when and the resolution) or closed as rejected / duplicate (needs a
  reason; the report is kept). Not every issue passes through every state.
  Asking the reporter for more information keeps the issue open.
* **Repair versus safe reuse.** Management may mark the target out of service
  on an issue. Resolving the repair does not lift that; only a separate
  return-to-service verification by management, with its evidence, does.
* **Hazards.** A reporter's hazard flag is a fact, not a severity. Staff hand
  the issue to the existing incident workflow by linking an incident they
  created there; nothing here picks a severity.
* **Reporter notices.** Information requests and outcomes create one in-app
  notice per event for the reporter, only while the reporter is still a
  current member with access. Each notice records its own delivery state and
  can be retried without repeating the work. No SMS; email is not built.
* **Visits.** A work visit groups existing open issues with a time, materials
  and an access plan. Each issue keeps its own owner, evidence and outcome:
  completing a visit resolves nothing and grants nobody access.

Every change names the version it read and a request id. A different version
is refused with the current record (no last write wins); the same request id
with the same body returns the recorded result instead of acting twice.

Not built, and said so by ``capabilities``: inspections, contractor access,
capital budgets, photo attachments and email notices.

Utility failures (FF-18-R007), behind ``FACILITY_FEATURES=utility_failures``:
a report may name the failed utility. The V3.1 barn lifecycle (adopted,
C0-015) says "Water, electrical, drainage, ventilation, fire, gate, fencing,
and access-control failures require heightened escalation", so such a report
also sends an immediate in-app notice. It sets no severity. QR-095 lets the
person on the spot make a timely judgment and reach a superior directly, so the
report can say what was done there and then.

Founder decision, 27 Oct (FOUNDER_ROW_DECISIONS_2026-10-27 A24): "Each barn
names a primary and a backup facility contact (by default the barn owner, then
a manager). A failure report notifies both at once, lists the affected horses
and services, and links to the incident and any care follow-up. No automatic
outside calls." Where no contact can be found, every current barn lead is
told rather than no one.
"""
from __future__ import annotations

import hashlib
import json
import re
import uuid
from copy import deepcopy
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from fastapi import HTTPException
from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError

from core.account_memberships import PRINCIPAL_STATUS_PROJECTION, principal_is_current
from core.permissions import STAFF_ASSIGNMENT_TARGET_ROLES, can, require_permission
from core.tenancy import barn_filter, resolve_barn_id

# Distinct from the facility_maintenance_* collections of the removed dormant facility_report_sources.py.
ISSUES = "maintenance_issues"
TEAMS = "maintenance_teams"
RESPONSIBILITIES = "maintenance_routes"
VISITS = "maintenance_visits"

REPORT_CAP = "operations:read"     # who may report a problem and follow their own reports
WORK_CAP = "operations:write"      # who works the list
MANAGE_CAP = "barn:manage"         # who configures teams, restricts and verifies safe reuse

REPORTED, ASSIGNED, IN_PROGRESS, AWAITING_PARTS = "reported", "assigned", "in_progress", "awaiting_parts"
RESOLVED, CLOSED = "resolved", "closed"
OPEN_STATES = (REPORTED, ASSIGNED, IN_PROGRESS, AWAITING_PARTS)
STATUSES = OPEN_STATES + (RESOLVED, CLOSED)
# Ordinary work moves. Resolve, close and reopen have their own rules below.
MOVES = {
    "start": ({REPORTED, ASSIGNED}, IN_PROGRESS),
    "await_parts": ({IN_PROGRESS}, AWAITING_PARTS),
    "resume": ({AWAITING_PARTS}, IN_PROGRESS),
}
DISPOSITIONS = ("rejected", "duplicate")

# Targets. Equipment and stalls are existing records checked in the barn;
# "place" is a named spot with no record yet (a roof, a gate, a water line).
TARGET_KINDS = {"equipment_item": "equipment_items", "stall": "stall_assignments", "place": None}
DEFAULT_TARGET = "*"

NOTICE_KINDS = ("information_requested", "resolved", "closed")
VISIT_PLANNED, VISIT_DONE, VISIT_CANCELLED = "planned", "done", "cancelled"

MEMBERSHIPS = "account_memberships"
REQUEST_LOG = 50
MAX_HISTORY = 500
MAX_NOTES = 200
MAX_TEAM_MEMBERS = 50
MAX_VISIT_ISSUES = 50
_REQUEST_ID = re.compile(r"^[A-Za-z0-9_-]{6,128}$")

UTILITY_FEATURE = "utility_failures"
UTILITY_KINDS = ("water", "electrical", "drainage", "ventilation", "fire", "gate", "fencing", "access_control")
CONTACTS = "facility_contacts"
MAX_AFFECTED_HORSES = 50
MAX_AFFECTED_SERVICES = 10
MAX_CARE_TASKS = 20
LEAD_ROLES = ("admin", "barn_owner", "barn_manager")


def utility_enabled() -> bool:
    from core import facility_features
    return facility_features.enabled(UTILITY_FEATURE)


UNAVAILABLE = {
    "photos": "Photo attachments are not available yet. Describe what you saw.",
    "inspections": "Scheduled inspections are not available yet.",
    "contractor_access": "Contractor access is not available. A visit grants nobody access.",
    "capital_budget": "Capital budgets are not available yet.",
    "email_notices": "Reporter notices are in-app only. Email is not available yet.",
    "sms_notices": "Maintenance never sends routine text messages.",
}
_indexed: set = set()


# ---------------------------------------------------------------- helpers

def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _new(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:24]}"


def _digest(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, default=str).encode()).hexdigest()


def _bad(message: str, status: int = 422) -> HTTPException:
    return HTTPException(status, message)


def _changed(code: str, message: str, current: Any = None) -> HTTPException:
    detail: Dict[str, Any] = {"code": code, "message": message}
    if current is not None:
        detail["current"] = current
    return HTTPException(409, detail)


def _unavailable() -> HTTPException:
    # One answer for "missing" and "not yours", so a link leaks nothing.
    return HTTPException(404, "This maintenance record is unavailable.")


def request_id_of(value: Any) -> str:
    if not isinstance(value, str) or not _REQUEST_ID.match(value):
        raise _bad("request_id must be 6 to 128 letters, digits, '-' or '_'.")
    return value


def _id(value: Any, field: str) -> str:
    # Ids reach Mongo filters; a dict here would be a query operator.
    if not isinstance(value, str) or not value or len(value) > 100:
        raise _bad(f"{field} is required.")
    return value


def _version(body: Dict[str, Any]) -> int:
    value = body.get("version")
    if type(value) is not int:
        raise _bad("version must be the whole-number version you last read.")
    return value


def _text(value: Any, field: str, limit: int, *, required: bool = False) -> Optional[str]:
    if value is None or (isinstance(value, str) and not value.strip()):
        if required:
            raise _bad(f"{field} is required.")
        return None
    if not isinstance(value, str) or len(value.strip()) > limit:
        raise _bad(f"{field} must be text of at most {limit} characters.")
    return value.strip()


def _instant(value: Any, field: str, *, required: bool = False) -> Optional[str]:
    """An ISO instant with an explicit offset, or None for 'unknown'."""
    if value is None or value == "":
        if required:
            raise _bad(f"{field} is required.")
        return None
    if not isinstance(value, str) or len(value) > 64:
        raise _bad(f"{field} must be a date and time with a timezone offset.")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        raise _bad(f"{field} must be a date and time with a timezone offset.")
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise _bad(f"{field} must say its timezone offset.")
    return parsed.astimezone(timezone.utc).isoformat()


def _actor(user: Dict[str, Any]) -> Dict[str, Any]:
    return {"user_id": user.get("id"), "name": user.get("full_name") or user.get("name") or "A team member"}


def _logged(doc: Dict[str, Any], request_id: str, body_hash: str) -> bool:
    """True when this request id already applied with this body; a reused id
    with a different body is refused rather than mistaken for a replay."""
    for row in doc.get("request_log") or []:
        if row.get("request_id") == request_id:
            if row.get("body_hash") != body_hash:
                raise _changed("request_id_reused", "That request id was already used for a different change.")
            return True
    return False


def _log_push(request_id: str, op: str, user, body_hash: str) -> Dict[str, Any]:
    entry = {"request_id": request_id, "op": op, "by_user_id": user.get("id"), "at": _now(), "body_hash": body_hash}
    return {"$each": [entry], "$slice": -REQUEST_LOG}


def _event(action: str, user, **fields: Any) -> Dict[str, Any]:
    return {"id": _new("fme"), "action": action, "at": _now(), "by": _actor(user), **fields}


def is_worker(user) -> bool:
    return can(user, WORK_CAP)


def is_manager(user) -> bool:
    return can(user, MANAGE_CAP)


async def ensure_indexes(db) -> None:
    key = id(db)
    if key in _indexed:
        return
    await db[ISSUES].create_index([("barn_id", 1), ("reporter.user_id", 1), ("create_request_id", 1)],
                                  unique=True, name="facility_maintenance_issue_create_request")
    await db[ISSUES].create_index([("barn_id", 1), ("status", 1), ("entered_at", -1)],
                                  name="facility_maintenance_issues_by_status")
    await db[TEAMS].create_index([("barn_id", 1), ("create_request_id", 1)], unique=True,
                                 name="facility_maintenance_team_create_request")
    await db[RESPONSIBILITIES].create_index([("barn_id", 1), ("target_kind", 1), ("target_id", 1)], unique=True,
                                            name="facility_maintenance_one_responsibility")
    await db[VISITS].create_index([("barn_id", 1), ("create_request_id", 1)], unique=True,
                                  name="facility_maintenance_visit_create_request")
    await db[CONTACTS].create_index("barn_id", unique=True, name="facility_contacts_barn")
    _indexed.add(key)


def capabilities(enabled: bool, user) -> Dict[str, Any]:
    utility = enabled and utility_enabled()
    unavailable = dict(UNAVAILABLE)
    return {
        "enabled": enabled,
        "can_report": enabled and can(user, REPORT_CAP),
        "can_work": enabled and is_worker(user),
        "can_manage": enabled and is_manager(user),
        "target_kinds": list(TARGET_KINDS),
        "utility_kinds": list(UTILITY_KINDS) if utility else [],
        "unavailable": unavailable,
    }


# ---------------------------------------------------------------- people

async def barn_principal(db, barn_id: str, user_id: Any) -> Optional[Dict[str, Any]]:
    """This person as a current member of this barn, with the role they hold
    here: their home barn's role, or an active second-barn membership's
    (core/active_barn.py). None for a pending, suspended or ended account, or
    someone who is not a member of the barn."""
    if not isinstance(user_id, str) or not user_id or len(user_id) > 100:
        return None
    # Oldest first (_id order): if a person has duplicate rows, barn_principal and barn_principals pick the same one.
    row = await db.users.find_one({"id": user_id}, {**PRINCIPAL_STATUS_PROJECTION, "full_name": 1, "role": 1,
                                                  "barn_id": 1, "delegated_capabilities": 1}, sort=[("_id", 1)])
    if not row or not principal_is_current(row):
        return None
    name = row.get("full_name") or "Member"
    if resolve_barn_id(row) == barn_id:
        return {"id": row["id"], "name": name, "role": row.get("role"),
                "delegated_capabilities": row.get("delegated_capabilities") or ()}
    membership = await db[MEMBERSHIPS].find_one(
        {"user_id": user_id, "membership_status": "active", "account_type": "facility",
         "source": {"$ne": "users_mirror"}, "$or": [{"barn_id": barn_id}, {"account_id": barn_id}]},
        {"_id": 0, "role": 1}, sort=[("_id", 1)])
    # Deliberate (lead, 2 Nov): an active membership with no role is not membership; it never inherits the home role.
    if not membership:
        return None
    return {"id": row["id"], "name": name, "role": membership.get("role") or row.get("role")}


async def barn_principals(db, barn_id: str, user_ids: List[Any]) -> Dict[str, Dict[str, Any]]:
    """barn_principal for many people at once: the same rules, in one users query and one memberships
    query instead of one or two per person. Returns {user_id: person} for those who are current members."""
    ids = list(dict.fromkeys(u for u in user_ids if isinstance(u, str) and u and len(u) <= 100))
    if not ids:
        return {}
    rows = await db.users.find({"id": {"$in": ids}}, {**PRINCIPAL_STATUS_PROJECTION, "full_name": 1, "role": 1,
                                                     "barn_id": 1, "delegated_capabilities": 1}).sort("_id", 1).to_list(None)
    out: Dict[str, Dict[str, Any]] = {}
    elsewhere: Dict[str, Dict[str, Any]] = {}
    first: set = set()
    for row in rows:
        if row["id"] in first:  # a duplicate row: barn_principal reads only the oldest
            continue
        first.add(row["id"])
        if not principal_is_current(row):
            continue
        name = row.get("full_name") or "Member"
        if resolve_barn_id(row) == barn_id:
            out[row["id"]] = {"id": row["id"], "name": name, "role": row.get("role"),
                              "delegated_capabilities": row.get("delegated_capabilities") or ()}
        else:
            elsewhere[row["id"]] = row
    if elsewhere:
        async for m in db[MEMBERSHIPS].find(
                {"user_id": {"$in": sorted(elsewhere)}, "membership_status": "active", "account_type": "facility",
                 "source": {"$ne": "users_mirror"}, "$or": [{"barn_id": barn_id}, {"account_id": barn_id}]},
                {"_id": 0, "user_id": 1, "role": 1}).sort("_id", 1):
            uid = m.get("user_id")
            row = elsewhere.pop(uid, None) if isinstance(uid, str) else None  # the oldest membership decides, as find_one does
            # Deliberate, as in barn_principal: a membership with no role field is not membership here.
            if row and "role" in m:
                out[row["id"]] = {"id": row["id"], "name": row.get("full_name") or "Member",
                                  "role": m.get("role") or row.get("role")}
    return out


async def _staff_member(db, barn_id: str, user_id: Any, field: str) -> Dict[str, Any]:
    person = await barn_principal(db, barn_id, _id(user_id, field))
    if not person or person["role"] not in STAFF_ASSIGNMENT_TARGET_ROLES:
        raise _bad("Choose a current staff member of this barn.")
    return {"user_id": person["id"], "name": person["name"]}


# ---------------------------------------------------------------- targets

async def _target(db, user, raw: Any) -> Dict[str, Any]:
    if not isinstance(raw, dict):
        raise _bad("target must name what the problem is with.")
    kind = raw.get("kind")
    if not isinstance(kind, str) or kind not in TARGET_KINDS:
        raise _bad("target.kind must be one of: " + ", ".join(TARGET_KINDS) + ".")
    if kind == "place":
        label = _text(raw.get("label"), "target.label", 120, required=True)
        return {"kind": kind, "id": None, "label": label}
    target_id = _id(raw.get("id"), "target.id")
    row = await db[TARGET_KINDS[kind]].find_one(barn_filter(user, {"id": target_id, "archived_at": {"$exists": False}}),
                                                {"_id": 0, "id": 1, "data": 1})
    if not row:
        raise _bad("That item or stall is not in this barn.", 404)
    return {"kind": kind, "id": target_id, "label": _target_label(kind, row)}


def _target_label(kind: str, row: Dict[str, Any]) -> str:
    data = row.get("data") or {}
    label = data.get("name") if kind == "equipment_item" else data.get("stall_id")
    return str(label or row["id"])[:120]


async def targets(db, user) -> Dict[str, Any]:
    """Items and stalls a worker can pick. Reporters without work access
    report a named place, or arrive from an item's own page."""
    require_permission(user, WORK_CAP)
    out: Dict[str, Any] = {}
    for kind in ("equipment_item", "stall"):
        rows = await db[TARGET_KINDS[kind]].find(barn_filter(user, {"archived_at": {"$exists": False}}),
                                                 {"_id": 0, "id": 1, "data": 1}).to_list(1000)
        out[kind] = sorted(({"id": r["id"], "label": _target_label(kind, r)} for r in rows), key=lambda t: t["label"])
    return out


async def people(db, user) -> Dict[str, Any]:
    """Current staff of this barn who can be assigned work or join a team."""
    require_permission(user, WORK_CAP)
    barn_id = resolve_barn_id(user)
    staff_roles = sorted(STAFF_ASSIGNMENT_TARGET_ROLES)
    home = await db.users.find(barn_filter(user, {"role": {"$in": staff_roles}}), {"_id": 0, "id": 1}).to_list(None)
    guests = await db[MEMBERSHIPS].find(
        {"membership_status": "active", "account_type": "facility", "source": {"$ne": "users_mirror"},
         "role": {"$in": staff_roles}, "$or": [{"barn_id": barn_id}, {"account_id": barn_id}]},
        {"_id": 0, "user_id": 1}).to_list(None)
    items = []
    for user_id in dict.fromkeys([r.get("id") for r in home] + [g.get("user_id") for g in guests]):
        person = await barn_principal(db, barn_id, user_id)
        if person and person["role"] in STAFF_ASSIGNMENT_TARGET_ROLES:
            items.append({"id": person["id"], "name": person["name"], "role": person["role"]})
    return {"items": sorted(items, key=lambda p: p["name"])}


async def _responsible_team(db, barn_id: str, target: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """The team configured for this target, else the barn default. Archived
    teams route nowhere: the issue stays Unassigned rather than mis-routed."""
    candidates = []
    if target.get("id"):
        candidates.append({"barn_id": barn_id, "target_kind": target["kind"], "target_id": target["id"]})
    candidates.append({"barn_id": barn_id, "target_kind": DEFAULT_TARGET, "target_id": DEFAULT_TARGET})
    for query in candidates:
        row = await db[RESPONSIBILITIES].find_one(query, {"_id": 0})
        if row and row.get("team_id"):
            team = await db[TEAMS].find_one({"barn_id": barn_id, "id": row["team_id"], "archived": False}, {"_id": 0})
            return {"id": team["id"], "name": team["name"]} if team else None
    return None


# ---------------------------------------------------------------- views

def _public_notes(issue: Dict[str, Any]) -> List[Dict[str, Any]]:
    return [deepcopy(n) for n in issue.get("notes") or [] if n.get("visibility") == "reporter"]


def issue_view(issue: Dict[str, Any], user) -> Dict[str, Any]:
    """Workers see the whole record. A reporter sees their own report's state,
    replies addressed to them, questions asked of them and the outcome, but
    never internal notes, the incident link or other people's records."""
    base = {key: deepcopy(issue.get(key)) for key in (
        "id", "version", "status", "target", "description", "observed_at", "entered_at", "reporter",
        "potential_hazard", "information_requests", "resolution", "resolution_amendments", "disposition",
        "service")}
    # FF-18-R007: the failed utility and what was done on the spot.
    base.update({key: deepcopy(issue[key]) for key in ("utility_kind", "action_taken", "affected") if key in issue})
    if "escalation" in issue:
        escalation = issue["escalation"] or {}
        base["escalation"] = (deepcopy(escalation) if is_worker(user)
                              else {"level": escalation.get("level"), "anyone_told": bool(escalation.get("notified"))})
    base["team"] = deepcopy(issue.get("team"))
    base["setup_needed"] = issue.get("status") in OPEN_STATES and not issue.get("team")
    base["open"] = issue.get("status") in OPEN_STATES
    if is_worker(user):
        base.update({key: deepcopy(issue.get(key)) for key in ("assignee", "notes", "history", "incident_id", "care_task_ids",
                                                              "visit_ids", "notices")})
        return base
    # Who on the staff did what stays with the staff.
    base["notes"] = [{k: n.get(k) for k in ("id", "text", "at")} for n in _public_notes(issue)]
    base["information_requests"] = [{k: r.get(k) for k in ("id", "question", "asked_at", "answer", "answered_at")}
                                    for r in issue.get("information_requests") or []]
    resolution = issue.get("resolution")
    if resolution:
        # The typed "who did it" is often a staff name, so the reporter never sees it.
        base["resolution"] = {"work_performed": resolution.get("work_performed"), "resolution": resolution.get("resolution"),
                              "performed_at": resolution.get("performed_at"), "performer": {"name": "Barn staff"}}
    base["resolution_amendments"] = []
    disposition = issue.get("disposition")
    if disposition:
        base["disposition"] = {k: disposition.get(k) for k in ("kind", "reason", "at")}
    service = issue.get("service") or {}
    base["service"] = {"restricted": bool(service.get("restricted")),
                       "returned_to_service_at": (service.get("verification") or {}).get("at")}
    base["awaiting_your_answer"] = any(not r.get("answer") for r in issue.get("information_requests") or [])
    return base


def _readable_filter(user, extra: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    query = barn_filter(user, extra)
    if not is_worker(user):
        query["reporter.user_id"] = user.get("id")
    return query


async def _issue(db, user, issue_id: str) -> Dict[str, Any]:
    require_permission(user, REPORT_CAP)
    row = await db[ISSUES].find_one(_readable_filter(user, {"id": _id(issue_id, "issue_id")}), {"_id": 0})
    if not row:
        raise _unavailable()
    return row


async def get_issue(db, user, issue_id: str) -> Dict[str, Any]:
    return issue_view(await _issue(db, user, issue_id), user)


async def list_issues(db, user, *, scope: str = "open") -> Dict[str, Any]:
    require_permission(user, REPORT_CAP)
    extra: Dict[str, Any] = {}
    if scope == "open":
        extra["status"] = {"$in": list(OPEN_STATES)}
    elif scope == "closed":
        extra["status"] = {"$in": [RESOLVED, CLOSED]}
    elif scope != "all":
        raise _bad("scope must be open, closed or all.")
    rows = await db[ISSUES].find(_readable_filter(user, extra), {"_id": 0}).sort("entered_at", -1).to_list(500)
    items = [issue_view(row, user) for row in rows]
    out: Dict[str, Any] = {"items": items}
    if is_worker(user):
        out["unassigned"] = sum(1 for i in items if i["setup_needed"])
        out["hazards_without_incident"] = sum(1 for row in rows if row.get("potential_hazard")
                                             and row.get("status") in OPEN_STATES and not row.get("incident_id"))
    return out


# ---------------------------------------------------------------- report

async def report_issue(db, user, body: Dict[str, Any]) -> Dict[str, Any]:
    """Commit one canonical issue and return its receipt. The same request id
    returns the same receipt, so a client that lost the answer can ask again."""
    require_permission(user, REPORT_CAP)
    if not principal_is_current(user):
        raise HTTPException(403, "Your account cannot report problems right now.")
    await ensure_indexes(db)
    request_id = request_id_of(body.get("request_id"))
    barn_id = resolve_barn_id(user)
    # The original four fields hash as before, so earlier receipts still replay;
    # the utility fields join the hash only when a report carries them.
    hashed = {k: body.get(k) for k in ("target", "description", "observed_at", "potential_hazard")}
    hashed.update({k: body[k] for k in ("utility_kind", "action_taken", "affected_horse_ids", "affected_services")
                   if body.get(k) is not None})
    body_hash = _digest(["report", hashed])
    existing = await db[ISSUES].find_one({"barn_id": barn_id, "reporter.user_id": user.get("id"),
                                          "create_request_id": request_id}, {"_id": 0})
    if existing:
        if existing.get("create_body_hash") != body_hash:
            raise _changed("request_id_reused", "That request id was already used for a different report.")
        if existing.get("utility_kind") and not (existing.get("escalation") or {}).get("complete"):
            # A resend finishes an escalation the first answer did not complete.
            existing = await escalate_utility_failure(db, existing, user)
        return {"receipt": _receipt(existing), "issue": issue_view(existing, user), "replayed": True}
    if body.get("photo_refs"):
        raise _bad(UNAVAILABLE["photos"])
    target = await _target(db, user, body.get("target"))
    description = _text(body.get("description"), "description", 4000, required=True)
    observed_at = _instant(body.get("observed_at"), "observed_at")
    hazard = body.get("potential_hazard", False)
    if type(hazard) is not bool:
        raise _bad("potential_hazard must be true or false.")
    utility_kind, action_taken = None, None
    if body.get("utility_kind") is not None or body.get("action_taken") is not None:
        if not utility_enabled():
            raise _bad("Utility failure reports are not available.")
        if body.get("utility_kind") is not None and body.get("utility_kind") not in UTILITY_KINDS:
            raise _bad("utility_kind must be one of: " + ", ".join(UTILITY_KINDS) + ".")
        utility_kind = body.get("utility_kind")
        if utility_kind is None:
            raise _bad("action_taken goes with a utility_kind: say which utility failed.")
        action_taken = _text(body.get("action_taken"), "action_taken", 1000) if body.get("action_taken") is not None else None
    affected = None
    if body.get("affected_horse_ids") is not None or body.get("affected_services") is not None:
        if not utility_kind:
            raise _bad("Affected horses and services go with a utility failure: say which utility failed.")
        affected = await _affected(db, barn_id, body.get("affected_horse_ids"), body.get("affected_services"))
    team = await _responsible_team(db, barn_id, target)
    now = _now()
    issue_id = _new("fmi")
    doc = {
        "id": issue_id, "barn_id": barn_id, "version": 1, "status": REPORTED,
        "create_request_id": request_id, "create_body_hash": body_hash,
        "target": target, "description": description, "observed_at": observed_at, "entered_at": now,
        "reporter": _actor(user), "potential_hazard": hazard,
        **({"utility_kind": utility_kind} if utility_kind else {}),
        **({"action_taken": action_taken} if action_taken else {}),
        **({"affected": affected} if affected else {}),
        "care_task_ids": [],
        "team": team, "assignee": None, "information_requests": [], "notes": [],
        "resolution": None, "resolution_amendments": [], "disposition": None,
        "service": {"restricted": False, "restriction": None, "verification": None},
        "incident_id": None, "visit_ids": [], "notices": [],
        "history": [_event("reported", user, to=REPORTED,
                           routed_to=(team or {}).get("id"), unassigned_reason=None if team else "no_responsible_team")],
        "request_log": [],
        "updated_at": now,
    }
    try:
        await db[ISSUES].insert_one(dict(doc))
    except DuplicateKeyError:
        # A concurrent retry of the same request won; answer with its receipt.
        return await report_issue(db, user, body)
    if utility_kind:
        doc = await escalate_utility_failure(db, doc, user)
    return {"receipt": _receipt(doc), "issue": issue_view(doc, user), "replayed": False}


async def _affected(db, barn_id: str, horse_ids: Any, services: Any) -> Dict[str, Any]:
    horses: List[Dict[str, Any]] = []
    if horse_ids is not None:
        if not isinstance(horse_ids, list) or len(horse_ids) > MAX_AFFECTED_HORSES:
            raise _bad(f"affected_horse_ids is a list of at most {MAX_AFFECTED_HORSES} horses.")
        ids = list(dict.fromkeys(_id(h, "affected_horse_ids") for h in horse_ids))
        rows = await db.horses.find({"barn_id": barn_id, "id": {"$in": ids}, "archived_at": {"$exists": False}},
                                    {"_id": 0, "id": 1, "name": 1}).to_list(MAX_AFFECTED_HORSES)
        if len(rows) != len(ids):
            raise _bad("Each affected horse must be a current horse of this barn.")
        names = {r["id"]: r.get("name") or "Horse" for r in rows}
        horses = [{"id": i, "name": names[i]} for i in ids]
    labels: List[str] = []
    if services is not None:
        if not isinstance(services, list) or len(services) > MAX_AFFECTED_SERVICES:
            raise _bad(f"affected_services is a list of at most {MAX_AFFECTED_SERVICES} services.")
        for item in services:
            label = _text(item, "affected_services", 60, required=True)
            if label.lower() not in {x.lower() for x in labels}:
                labels.append(label)
    return {"horses": horses, "services": labels}


async def _barn_leads(db, barn_id: str) -> List[str]:
    """Current leads of this barn: home-barn leads and leads by an active
    facility membership here (core/active_barn.py)."""
    ids = {row["id"] for row in await db.users.find({"barn_id": barn_id, "role": {"$in": list(LEAD_ROLES)}},
                                                   {"_id": 0, "id": 1}).to_list(500)}
    rows = await db.account_memberships.find(
        {"membership_status": "active", "account_type": "facility", "role": {"$in": list(LEAD_ROLES)},
         "$or": [{"barn_id": barn_id}, {"account_id": barn_id}]}, {"_id": 0, "user_id": 1}).to_list(500)
    ids |= {row["user_id"] for row in rows if row.get("user_id")}
    people = await db.users.find({"id": {"$in": sorted(ids)}}, {**PRINCIPAL_STATUS_PROJECTION, "id": 1}).to_list(1000)
    return sorted(p["id"] for p in people if principal_is_current(p))


async def _current_with_role(db, barn_id: str, role: str) -> List[Dict[str, Any]]:
    """Current people holding ``role`` in this barn (home or by membership), by name."""
    ids = {row["id"] for row in await db.users.find({"barn_id": barn_id, "role": role}, {"_id": 0, "id": 1}).to_list(200)}
    ids |= {row["user_id"] for row in await db[MEMBERSHIPS].find(
        {"membership_status": "active", "account_type": "facility", "role": role,
         "$or": [{"barn_id": barn_id}, {"account_id": barn_id}]}, {"_id": 0, "user_id": 1}).to_list(200) if row.get("user_id")}
    people = [p for p in [await barn_principal(db, barn_id, uid) for uid in sorted(ids)] if p and p["role"] == role]
    people.sort(key=lambda p: (p["name"].lower(), p["id"]))
    return [{"user_id": p["id"], "name": p["name"]} for p in people]


async def facility_contacts(db, barn_id: str) -> Dict[str, Any]:
    """The barn's primary and backup facility contact: the named people while they are still staff
    here, otherwise the next distinct default (the barn owner, then managers, then other leads)."""
    row = await db[CONTACTS].find_one({"barn_id": barn_id}, {"_id": 0}) or {}
    out: Dict[str, Any] = {"version": row.get("version", 0)}
    named: Dict[str, Optional[Dict[str, Any]]] = {}
    for slot in ("primary", "backup"):
        entry = row.get(slot)
        person = await barn_principal(db, barn_id, (entry or {}).get("user_id")) if entry else None
        if person and person["role"] in STAFF_ASSIGNMENT_TARGET_ROLES:
            named[slot] = {"user_id": person["id"], "name": person["name"], "source": "named"}
        else:
            named[slot] = None
            if entry:  # named, but no longer staff here: the default stands in
                out[slot + "_named_not_current"] = entry.get("name")
    defaults: List[Dict[str, Any]] = []
    for role in ("barn_owner", "barn_manager", "admin"):
        defaults += await _current_with_role(db, barn_id, role)
    taken = {c["user_id"] for c in named.values() if c}
    for slot in ("primary", "backup"):
        if named[slot] and (slot == "primary" or named[slot]["user_id"] != (named["primary"] or {}).get("user_id")):
            out[slot] = named[slot]
            continue
        used = {out[s]["user_id"] for s in ("primary",) if out.get(s)} | taken
        pick = next((d for d in defaults if d["user_id"] not in used), None)
        out[slot] = {**pick, "source": "default"} if pick else None
        if pick:
            taken.add(pick["user_id"])
    return out


async def set_facility_contacts(db, user, body: Dict[str, Any]) -> Dict[str, Any]:
    require_permission(user, MANAGE_CAP)
    await ensure_indexes(db)
    barn_id = resolve_barn_id(user)
    current = await db[CONTACTS].find_one({"barn_id": barn_id}, {"_id": 0}) or {"version": 0}
    if body.get("version") != current.get("version", 0):
        raise _changed("contacts_changed", "The facility contacts changed. Review them first.")
    primary = await _staff_member(db, barn_id, body.get("primary_user_id"), "primary_user_id")
    backup = (await _staff_member(db, barn_id, body["backup_user_id"], "backup_user_id")
              if body.get("backup_user_id") is not None else None)
    if backup and backup["user_id"] == primary["user_id"]:
        raise _bad("The backup contact is a different person from the primary.")
    doc = {"barn_id": barn_id, "primary": primary, "backup": backup, "version": current.get("version", 0) + 1,
           "updated_at": _now(), "updated_by": _actor(user)}
    fence = {"barn_id": barn_id, "version": current["version"]} if current.get("version") else {
        "barn_id": barn_id, "version": {"$exists": False}}
    try:
        result = await db[CONTACTS].update_one(fence, {"$set": doc}, upsert=not current.get("version"))
    except DuplicateKeyError:
        result = None
    if result is None or (getattr(result, "matched_count", 0) == 0 and not getattr(result, "upserted_id", None)):
        raise _changed("contacts_changed", "The facility contacts changed. Review them first.")
    return await facility_contacts(db, barn_id)


async def escalate_utility_failure(db, issue: Dict[str, Any], reporter) -> Dict[str, Any]:
    """FF-18-R007: an immediate in-app notice to the barn's primary and backup facility contacts
    at once (every current barn lead when no contact can be found), each recorded as told or
    failed. It never fails the report: an escalation that could not finish is completed by a
    resend of the same report, and the deterministic notice ids keep anyone from being told twice.
    In-app only: no automatic outside calls."""
    import logging
    previous = issue.get("escalation") or {}
    told = set(previous.get("told") or [])
    failed: List[str] = []
    now = _now()
    fallback = False
    try:
        contacts = await facility_contacts(db, issue["barn_id"])
        recipients = [c["user_id"] for c in (contacts.get("primary"), contacts.get("backup")) if c]
        leads = [uid for uid in dict.fromkeys(recipients) if uid != reporter.get("id")]
        if not leads:  # nobody but the reporter: every other current lead is told rather than no one
            leads, fallback = [uid for uid in await _barn_leads(db, issue["barn_id"]) if uid != reporter.get("id")], True
    except Exception:
        logging.getLogger(__name__).exception("utility failure contacts unavailable for %s", issue.get("id"))
        leads, failed = [], ["contacts_unavailable"]
    affected = issue.get("affected") or {}
    parts = []
    if affected.get("horses"):
        parts.append("Horses: " + ", ".join(h["name"] for h in affected["horses"][:10]))
    if affected.get("services"):
        parts.append("Services: " + ", ".join(affected["services"]))
    summary = " · ".join([*parts, (issue.get("description") or "")[:200]])[:400]
    for uid in leads:
        if uid in told:
            continue
        nid = "fmu_" + _digest([issue["id"], uid])[:32]
        try:
            from core import in_app_notices  # C47: the one in-app notice writer (call time)
            await in_app_notices.insert_one(db, {
                "_id": nid, "id": nid, "user_id": uid, "event_id": issue["id"], "barn_id": issue["barn_id"],
                "event_type": "facility_maintenance.utility_failure", "category": "facility_maintenance",
                "title": f"Utility failure: {issue['utility_kind'].replace('_', ' ')}",
                "summary": summary,
                "subject_horse_ids": [h["id"] for h in affected.get("horses") or []],
                "link": f"/maintenance/issues/{issue['id']}", "link_label": "Open the report",
                "occurred_at": now, "read_at": None, "created_at": now,
            })
            told.add(uid)
        except DuplicateKeyError:
            told.add(uid)
        except Exception:
            logging.getLogger(__name__).exception("utility failure notice failed for %s", issue.get("id"))
            failed.append(uid)
    escalation = {"level": "heightened", "told": sorted(told), "notified": len(told), "failed": failed,
                  "to": "barn_leads" if fallback else "facility_contacts",
                  "complete": not failed, "at": previous.get("at") or now, "updated_at": now}
    try:
        await db[ISSUES].update_one({"id": issue["id"], "barn_id": issue["barn_id"]}, {"$set": {"escalation": escalation}})
    except Exception:
        logging.getLogger(__name__).exception("utility failure escalation not recorded for %s", issue.get("id"))
        escalation["complete"] = False
    return {**issue, "escalation": escalation}


def _receipt(doc: Dict[str, Any]) -> Dict[str, Any]:
    return {"issue_id": doc["id"], "status": "reported", "request_id": doc["create_request_id"],
            "entered_at": doc["entered_at"], "routed_to_team": bool(doc.get("team"))}


# ---------------------------------------------------------------- actions

async def _assignee(db, user, raw: Any) -> Optional[Dict[str, Any]]:
    if raw is None:
        return None
    return await _staff_member(db, resolve_barn_id(user), raw, "assignee_id")


async def _team(db, user, raw: Any) -> Optional[Dict[str, Any]]:
    if raw is None:
        return None
    team = await db[TEAMS].find_one(barn_filter(user, {"id": _id(raw, "team_id"), "archived": False}), {"_id": 0})
    if not team:
        raise _bad("That maintenance team is not available.")
    return {"id": team["id"], "name": team["name"]}


async def act(db, user, issue_id: str, body: Dict[str, Any]) -> Dict[str, Any]:
    """Apply one named action to one issue, fenced on the version read."""
    action = body.get("action")
    if not isinstance(action, str):
        raise _bad("action is required.")
    request_id = request_id_of(body.get("request_id"))
    version = _version(body)
    current = await _issue(db, user, issue_id)
    body_hash = _digest(["act", body])
    if _logged(current, request_id, body_hash):
        return {"issue": issue_view(await _flush_notices(db, current), user), "replayed": True}
    if version != current["version"]:
        raise _changed("issue_changed", "This issue changed. Review its current version.", issue_view(current, user))
    status = current["status"]
    sets: Dict[str, Any] = {}
    pushes: Dict[str, Any] = {}
    notice: Optional[str] = None

    def worker() -> None:
        require_permission(user, WORK_CAP)

    def manager() -> None:
        require_permission(user, MANAGE_CAP)

    def must_be_open() -> None:
        if status not in OPEN_STATES:
            raise _changed("issue_not_open", "This issue is not open. Reopen it first.")

    if action == "assign":
        worker()
        must_be_open()
        team = await _team(db, user, body.get("team_id")) if "team_id" in body else current.get("team")
        assignee = await _assignee(db, user, body.get("assignee_id"))
        sets.update({"team": team, "assignee": assignee})
        to = (ASSIGNED if assignee else REPORTED) if status in (REPORTED, ASSIGNED) else status
        sets["status"] = to
        pushes["history"] = _event("assigned", user, frm=status, to=to, team_id=(team or {}).get("id"),
                                   assignee_id=(assignee or {}).get("user_id"))
    elif action in MOVES:
        worker()
        allowed, to = MOVES[action]
        if status not in allowed:
            raise _changed("move_not_allowed", f"An issue that is {status.replace('_', ' ')} cannot do that.")
        note = _text(body.get("note"), "note", 1000)
        sets["status"] = to
        pushes["history"] = _event(action, user, frm=status, to=to, note=note)
    elif action == "request_information":
        worker()
        must_be_open()
        question = _text(body.get("question"), "question", 1000, required=True)
        entry = {"id": _new("fmq"), "question": question, "asked_by": _actor(user), "asked_at": _now(),
                 "answer": None, "answered_at": None}
        pushes["information_requests"] = entry
        pushes["history"] = _event("information_requested", user, request_id=entry["id"])
        notice = "information_requested"
    elif action == "answer_information":
        must_be_open()
        if (current.get("reporter") or {}).get("user_id") != user.get("id") and not is_worker(user):
            raise _unavailable()
        question_id = _id(body.get("question_id"), "question_id")
        answer = _text(body.get("answer"), "answer", 2000, required=True)
        requests = deepcopy(current.get("information_requests") or [])
        target = next((r for r in requests if r["id"] == question_id), None)
        if target is None or target.get("answer"):
            raise _changed("question_not_open", "That question is already answered or does not exist.")
        target.update({"answer": answer, "answered_at": _now(), "answered_by": _actor(user)})
        sets["information_requests"] = requests
        pushes["history"] = _event("information_answered", user, question_id=question_id)
    elif action == "note":
        worker()
        visibility = body.get("visibility", "internal")
        if visibility not in ("internal", "reporter"):
            raise _bad("visibility must be internal or reporter.")
        if len(current.get("notes") or []) >= MAX_NOTES:
            raise _bad("This issue has as many notes as it can hold.")
        text = _text(body.get("text"), "text", 2000, required=True)
        pushes["notes"] = {"id": _new("fmn"), "text": text, "visibility": visibility, "by": _actor(user), "at": _now()}
        pushes["history"] = _event("note", user, visibility=visibility)
    elif action == "resolve":
        worker()
        must_be_open()
        resolution = await _resolution(db, user, body)
        sets.update({"status": RESOLVED, "resolution": resolution})
        pushes["history"] = _event("resolved", user, frm=status, to=RESOLVED)
        notice = "resolved"
    elif action == "amend_resolution":
        worker()
        if status != RESOLVED or not current.get("resolution"):
            raise _changed("not_resolved", "Only a resolved issue's resolution can be amended.")
        reason = _text(body.get("reason"), "reason", 1000, required=True)
        merged = {**{k: current["resolution"].get(k) for k in ("work_performed", "performed_at", "resolution")},
                  **{k: body[k] for k in ("work_performed", "performed_at", "resolution") if k in body}}
        if "performer_id" not in body and "performer_name" not in body:
            merged["performer_id"] = (current["resolution"].get("performer") or {}).get("user_id")
            merged["performer_name"] = (current["resolution"].get("performer") or {}).get("name")
        else:
            merged.update({k: body.get(k) for k in ("performer_id", "performer_name")})
        amended = await _resolution(db, user, merged)
        pushes["resolution_amendments"] = {"at": _now(), "by": _actor(user), "reason": reason,
                                           "previous": deepcopy(current["resolution"])}
        sets["resolution"] = amended
        pushes["history"] = _event("resolution_amended", user, reason=reason)
    elif action == "close":
        worker()
        must_be_open()
        kind = body.get("disposition")
        if kind not in DISPOSITIONS:
            raise _bad("disposition must be rejected or duplicate.")
        reason = _text(body.get("reason"), "reason", 1000, required=True)
        disposition: Dict[str, Any] = {"kind": kind, "reason": reason, "by": _actor(user), "at": _now(),
                                       "duplicate_of": None}
        if kind == "duplicate":
            other = _id(body.get("duplicate_of"), "duplicate_of")
            if other == issue_id or not await db[ISSUES].find_one(barn_filter(user, {"id": other}), {"_id": 0, "id": 1}):
                raise _bad("duplicate_of must be another issue in this barn.")
            disposition["duplicate_of"] = other
        sets.update({"status": CLOSED, "disposition": disposition})
        pushes["history"] = _event("closed", user, frm=status, to=CLOSED, disposition=kind, reason=reason)
        notice = "closed"
    elif action == "reopen":
        worker()
        if status not in (RESOLVED, CLOSED):
            raise _changed("issue_open", "This issue is already open.")
        reason = _text(body.get("reason"), "reason", 1000, required=True)
        # The earlier resolution or disposition stays in history; the issue
        # is back on the open list and needs working again.
        sets.update({"status": REPORTED, "assignee": None, "resolution": None, "disposition": None})
        pushes["history"] = _event("reopened", user, frm=status, to=REPORTED, reason=reason,
                                   previous_resolution=deepcopy(current.get("resolution")),
                                   previous_disposition=deepcopy(current.get("disposition")))
    elif action == "restrict":
        manager()
        if status == CLOSED:
            raise _changed("issue_closed", "A rejected or duplicate issue cannot restrict its target. Reopen it first.")
        if (current.get("service") or {}).get("restricted"):
            raise _changed("already_restricted", "This target is already marked out of service on this issue.")
        reason = _text(body.get("reason"), "reason", 1000, required=True)
        sets["service"] = {"restricted": True, "verification": None,
                           "restriction": {"reason": reason, "by": _actor(user), "at": _now()}}
        pushes["history"] = _event("restricted", user, reason=reason)
    elif action == "verify_return_to_service":
        manager()
        service = current.get("service") or {}
        if not service.get("restricted"):
            raise _changed("not_restricted", "This target is not marked out of service on this issue.")
        if status != RESOLVED:
            raise _changed("not_resolved", "Record the repair before verifying the target is safe to use.")
        evidence = _text(body.get("evidence"), "evidence", 2000, required=True)
        sets["service"] = {"restricted": False, "restriction": deepcopy(service.get("restriction")),
                           "verification": {"evidence": evidence, "by": _actor(user), "at": _now()}}
        pushes["history"] = _event("returned_to_service", user)
    elif action == "link_incident":
        worker()
        incident_id = _id(body.get("incident_id"), "incident_id")
        if not await db.incidents.find_one(barn_filter(user, {"id": incident_id}), {"_id": 0, "id": 1}):
            raise _bad("That incident is not in this barn.")
        if current.get("incident_id"):
            raise _changed("incident_linked", "This issue is already linked to an incident.")
        sets["incident_id"] = incident_id
        pushes["history"] = _event("incident_linked", user, incident_id=incident_id)
    elif action == "link_care_task":
        # FF-18-R007: the report links its care follow-up (a task of this barn).
        worker()
        task_id = _id(body.get("task_id"), "task_id")
        if not await db.tasks.find_one({"id": task_id, "barn_id": current["barn_id"]}, {"_id": 0, "id": 1}):
            raise _bad("That task is not in this barn.")
        linked = list(current.get("care_task_ids") or [])
        if task_id in linked:
            raise _changed("task_linked", "That task is already linked to this issue.")
        if len(linked) >= MAX_CARE_TASKS:
            raise _bad("This issue already links the most care tasks it can.")
        sets["care_task_ids"] = [*linked, task_id]
        pushes["history"] = _event("care_task_linked", user, task_id=task_id)
    else:
        raise _bad("Unknown action.")

    if len(current.get("history") or []) >= MAX_HISTORY:
        raise _bad("This issue's history is full. Open a new issue for further work.")
    if notice:
        # Recorded with the change itself, so a crash before delivery leaves
        # a pending notice that the next replay or retry delivers.
        pushes["notices"] = {"id": notice_id(issue_id, pushes["history"]["id"]), "kind": notice,
                             "event_id": pushes["history"]["id"], "channel": "in_app", "state": "pending", "attempts": 0}
    push_ops = {key: value for key, value in pushes.items()}
    push_ops["request_log"] = _log_push(request_id, action, user, body_hash)
    updated = await db[ISSUES].find_one_and_update(
        {"id": issue_id, "barn_id": current["barn_id"], "version": current["version"]},
        {"$set": {**sets, "updated_at": _now()}, "$inc": {"version": 1}, "$push": push_ops},
        projection={"_id": 0}, return_document=ReturnDocument.AFTER)
    if updated is None:
        latest = await _issue(db, user, issue_id)
        if _logged(latest, request_id, body_hash):  # the same request won the race
            return {"issue": issue_view(await _flush_notices(db, latest), user), "replayed": True}
        raise _changed("issue_changed", "This issue changed. Review its current version.", issue_view(latest, user))
    return {"issue": issue_view(await _flush_notices(db, updated), user), "replayed": False}


async def _resolution(db, user, body: Dict[str, Any]) -> Dict[str, Any]:
    work = _text(body.get("work_performed"), "work_performed", 2000, required=True)
    resolution = _text(body.get("resolution"), "resolution", 2000, required=True)
    performed_at = _instant(body.get("performed_at"), "performed_at", required=True)
    if performed_at > datetime.now(timezone.utc).isoformat():
        raise _bad("performed_at cannot be in the future.")
    performer: Dict[str, Any]
    if body.get("performer_id"):
        person = await barn_principal(db, resolve_barn_id(user), _id(body["performer_id"], "performer_id"))
        if not person:
            raise _bad("The person who did the work must be a current member of this barn, or give their name.")
        performer = {"user_id": person["id"], "name": person["name"]}
    else:
        name = _text(body.get("performer_name"), "performer_name", 120, required=True)
        performer = {"user_id": None, "name": name}
    return {"work_performed": work, "resolution": resolution, "performed_at": performed_at,
            "performer": performer, "recorded_by": _actor(user), "recorded_at": _now()}


# ---------------------------------------------------------------- notices

def notice_id(issue_id: str, event_id: str) -> str:
    """One inbox row per issue event, so a retry never notifies twice."""
    return "facmaint_" + hashlib.sha256(json.dumps([issue_id, event_id]).encode()).hexdigest()[:32]


_NOTICE_TITLES = {
    "information_requested": "More information needed on your maintenance report",
    "resolved": "Your maintenance report was resolved",
    "closed": "Your maintenance report was closed",
}


async def _reporter_can_receive(db, issue: Dict[str, Any]) -> bool:
    person = await barn_principal(db, issue["barn_id"], (issue.get("reporter") or {}).get("user_id"))
    return bool(person) and can(person, REPORT_CAP)


async def _deliver(db, issue: Dict[str, Any], notice: Dict[str, Any]) -> Dict[str, Any]:
    """Attempt one notice; returns its new delivery state. Never touches work."""
    out = dict(notice)
    out["attempts"] = int(notice.get("attempts") or 0) + 1
    out["last_attempt_at"] = _now()
    if not await _reporter_can_receive(db, issue):
        out.update({"state": "not_sent", "reason": "The reporter no longer has access to this barn."})
        return out
    ts = _now()
    try:
        from core import in_app_notices  # C47: the one in-app notice writer (call time)
        await in_app_notices.insert_one(db, {
            "_id": notice["id"], "id": notice["id"], "user_id": issue["reporter"]["user_id"], "barn_id": issue["barn_id"],
            "event_id": notice["event_id"], "event_type": "facility_maintenance." + notice["kind"],
            "category": "facility_maintenance", "title": _NOTICE_TITLES[notice["kind"]],
            # Safe content: what the report was about, never internal notes.
            "summary": f"About: {issue['target']['label']}"[:200],
            "link": f"/maintenance/issues/{issue['id']}", "link_label": "Open report",
            "occurred_at": ts, "read_at": None, "created_at": ts,
        })
        out.update({"state": "delivered", "reason": None})
    except DuplicateKeyError:
        out.update({"state": "delivered", "reason": None})  # an earlier attempt already landed
    except Exception:  # delivery failure is recorded, never raised into the work
        out.update({"state": "failed", "reason": "The in-app notice could not be saved. It can be retried."})
    return out


async def _set_notice(db, issue: Dict[str, Any], notice: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    return await db[ISSUES].find_one_and_update(
        {"id": issue["id"], "barn_id": issue["barn_id"], "notices.id": notice["id"]},
        {"$set": {"notices.$": notice}}, projection={"_id": 0}, return_document=ReturnDocument.AFTER)


async def _flush_notices(db, issue: Dict[str, Any]) -> Dict[str, Any]:
    """Deliver every notice still pending. Delivery never touches the work."""
    for notice in [n for n in issue.get("notices") or [] if n.get("state") == "pending"]:
        try:
            issue = await _set_notice(db, issue, await _deliver(db, issue, notice)) or issue
        except Exception:  # left pending: the next replay or retry delivers it
            continue
    return issue


async def retry_notice(db, user, issue_id: str, notice: str) -> Dict[str, Any]:
    require_permission(user, WORK_CAP)
    current = await _issue(db, user, issue_id)
    existing = next((n for n in current.get("notices") or [] if n.get("id") == notice), None)
    if existing is None:
        raise _unavailable()
    if existing.get("state") == "delivered":
        return {"issue": issue_view(current, user), "replayed": True}
    updated = await _set_notice(db, current, await _deliver(db, current, existing))
    return {"issue": issue_view(updated or current, user), "replayed": False}


# ---------------------------------------------------------------- teams

def _team_view(team: Dict[str, Any]) -> Dict[str, Any]:
    return {k: deepcopy(team.get(k)) for k in ("id", "name", "members", "archived", "version")}


async def list_teams(db, user) -> Dict[str, Any]:
    require_permission(user, WORK_CAP)
    teams = await db[TEAMS].find(barn_filter(user), {"_id": 0}).sort("name", 1).to_list(200)
    rules = await db[RESPONSIBILITIES].find(barn_filter(user), {"_id": 0}).to_list(500)
    return {"teams": [_team_view(t) for t in teams],
            "responsibilities": [{k: r.get(k) for k in ("target_kind", "target_id", "target_label", "team_id")}
                                 for r in rules]}


async def _members(db, user, raw: Any) -> List[Dict[str, Any]]:
    if raw is None:
        return []
    if (not isinstance(raw, list) or len(raw) > MAX_TEAM_MEMBERS
            or any(not isinstance(member, str) for member in raw)):
        raise _bad(f"member_ids must be a list of at most {MAX_TEAM_MEMBERS} people.")
    barn_id = resolve_barn_id(user)
    return [await _staff_member(db, barn_id, member, "member_ids") for member in dict.fromkeys(raw)]


def _replay(existing: Dict[str, Any], body_hash: str, what: str) -> None:
    if existing.get("create_body_hash") != body_hash:
        raise _changed("request_id_reused", f"That request id was already used for a different {what}.")


async def create_team(db, user, body: Dict[str, Any]) -> Dict[str, Any]:
    require_permission(user, MANAGE_CAP)
    await ensure_indexes(db)
    request_id = request_id_of(body.get("request_id"))
    barn_id = resolve_barn_id(user)
    body_hash = _digest(["team", {k: body.get(k) for k in ("name", "member_ids")}])
    existing = await db[TEAMS].find_one({"barn_id": barn_id, "create_request_id": request_id}, {"_id": 0})
    if existing:
        _replay(existing, body_hash, "team")
        return {**_team_view(existing), "replayed": True}
    name = _text(body.get("name"), "name", 80, required=True)
    doc = {"id": _new("fmt"), "barn_id": barn_id, "name": name, "members": await _members(db, user, body.get("member_ids")),
           "archived": False, "version": 1, "create_request_id": request_id, "create_body_hash": body_hash,
           "created_at": _now(), "created_by": _actor(user)}
    try:
        await db[TEAMS].insert_one(dict(doc))
    except DuplicateKeyError:
        return await create_team(db, user, body)
    return {**_team_view(doc), "replayed": False}


async def update_team(db, user, team_id: str, body: Dict[str, Any]) -> Dict[str, Any]:
    require_permission(user, MANAGE_CAP)
    version = _version(body)
    current = await db[TEAMS].find_one(barn_filter(user, {"id": _id(team_id, "team_id")}), {"_id": 0})
    if not current:
        raise _unavailable()
    sets: Dict[str, Any] = {}
    if "name" in body:
        sets["name"] = _text(body.get("name"), "name", 80, required=True)
    if "member_ids" in body:
        sets["members"] = await _members(db, user, body.get("member_ids"))
    if "archived" in body:
        if type(body["archived"]) is not bool:
            raise _bad("archived must be true or false.")
        sets["archived"] = body["archived"]
    updated = await db[TEAMS].find_one_and_update(
        {"id": team_id, "barn_id": current["barn_id"], "version": version},
        {"$set": {**sets, "updated_at": _now()}, "$inc": {"version": 1}},
        projection={"_id": 0}, return_document=ReturnDocument.AFTER)
    if updated is None:
        raise _changed("team_changed", "This team changed. Review its current version.", _team_view(current))
    return _team_view(updated)


async def set_responsibility(db, user, body: Dict[str, Any]) -> Dict[str, Any]:
    """Which team answers for a target, or the barn default ('*'). A null team
    removes the rule; new reports for that target then fall to the default."""
    require_permission(user, MANAGE_CAP)
    await ensure_indexes(db)
    barn_id = resolve_barn_id(user)
    kind = body.get("target_kind")
    if kind == DEFAULT_TARGET:
        target = {"kind": DEFAULT_TARGET, "id": DEFAULT_TARGET, "label": "Everything else"}
    elif kind in ("equipment_item", "stall"):
        target = await _target(db, user, {"kind": kind, "id": body.get("target_id")})
    else:
        raise _bad("target_kind must be equipment_item, stall or * for the barn default.")
    key = {"barn_id": barn_id, "target_kind": target["kind"], "target_id": target["id"]}
    # Fenced on the team the person saw, so two managers cannot silently
    # overwrite each other's routing.
    if "expected_team_id" not in body:
        raise _bad("expected_team_id must name the team you saw (null for none).")
    expected = body["expected_team_id"]
    if expected is not None:
        expected = _id(expected, "expected_team_id")
    current = await db[RESPONSIBILITIES].find_one(key, {"_id": 0, "team_id": 1})
    if (current or {}).get("team_id") != expected:
        raise _changed("routing_changed", "Someone changed this routing. Review the current team.",
                       {"team_id": (current or {}).get("team_id")})
    if body.get("team_id") is None:
        result = await db[RESPONSIBILITIES].delete_one({**key, "team_id": expected})
        if expected is not None and result.deleted_count != 1:
            raise _changed("routing_changed", "Someone changed this routing. Review the current team.")
        return {**{k: key[k] for k in ("target_kind", "target_id")}, "team_id": None}
    team = await _team(db, user, body.get("team_id"))
    fields = {"team_id": team["id"], "target_label": target["label"], "updated_at": _now(), "updated_by": _actor(user)}
    try:
        if expected is None:
            await db[RESPONSIBILITIES].insert_one({**key, **fields})
        else:
            result = await db[RESPONSIBILITIES].update_one({**key, "team_id": expected}, {"$set": fields})
            if result.modified_count != 1:
                raise DuplicateKeyError("routing changed")
    except DuplicateKeyError:
        raise _changed("routing_changed", "Someone changed this routing. Review the current team.")
    return {"target_kind": target["kind"], "target_id": target["id"], "target_label": target["label"],
            "team_id": team["id"]}


# ---------------------------------------------------------------- visits

def _visit_view(visit: Dict[str, Any]) -> Dict[str, Any]:
    return {k: deepcopy(visit.get(k)) for k in ("id", "title", "scheduled_for", "issue_ids", "materials",
                                                "access_plan", "status", "completion", "version", "created_by")}


async def _open_issue_ids(db, user, raw: Any) -> List[str]:
    if not isinstance(raw, list) or not raw or len(raw) > MAX_VISIT_ISSUES:
        raise _bad(f"issue_ids must list 1 to {MAX_VISIT_ISSUES} issues.")
    ids = list(dict.fromkeys(_id(v, "issue_ids") for v in raw))
    found = await db[ISSUES].find(barn_filter(user, {"id": {"$in": ids}, "status": {"$in": list(OPEN_STATES)}}),
                                  {"_id": 0, "id": 1}).to_list(len(ids))
    if len(found) != len(ids):
        raise _bad("A visit can only include open issues in this barn.")
    return ids


async def list_visits(db, user) -> Dict[str, Any]:
    require_permission(user, WORK_CAP)
    rows = await db[VISITS].find(barn_filter(user), {"_id": 0}).sort("scheduled_for", -1).to_list(200)
    return {"items": [_visit_view(v) for v in rows]}


async def create_visit(db, user, body: Dict[str, Any]) -> Dict[str, Any]:
    require_permission(user, WORK_CAP)
    await ensure_indexes(db)
    request_id = request_id_of(body.get("request_id"))
    barn_id = resolve_barn_id(user)
    body_hash = _digest(["visit", {k: body.get(k) for k in ("title", "scheduled_for", "issue_ids", "materials", "access_plan")}])
    existing = await db[VISITS].find_one({"barn_id": barn_id, "create_request_id": request_id}, {"_id": 0})
    if existing:
        _replay(existing, body_hash, "visit")
        return {**_visit_view(existing), "replayed": True}
    doc = {"id": _new("fmv"), "barn_id": barn_id, "version": 1, "status": VISIT_PLANNED,
           "title": _text(body.get("title"), "title", 120, required=True),
           "scheduled_for": _instant(body.get("scheduled_for"), "scheduled_for", required=True),
           "issue_ids": await _open_issue_ids(db, user, body.get("issue_ids")),
           "materials": _text(body.get("materials"), "materials", 2000),
           "access_plan": _text(body.get("access_plan"), "access_plan", 2000),
           "completion": None, "create_request_id": request_id, "create_body_hash": body_hash,
           "created_at": _now(), "created_by": _actor(user)}
    try:
        await db[VISITS].insert_one(dict(doc))
    except DuplicateKeyError:
        return await create_visit(db, user, body)
    await db[ISSUES].update_many({"barn_id": barn_id, "id": {"$in": doc["issue_ids"]}},
                                 {"$addToSet": {"visit_ids": doc["id"]}})
    return {**_visit_view(doc), "replayed": False}


async def complete_visit(db, user, visit_id: str, body: Dict[str, Any]) -> Dict[str, Any]:
    """Record that the visit happened. Each issue keeps its own state: this
    resolves nothing, and the answer lists what is still open."""
    require_permission(user, WORK_CAP)
    version = _version(body)
    current = await db[VISITS].find_one(barn_filter(user, {"id": _id(visit_id, "visit_id")}), {"_id": 0})
    if not current:
        raise _unavailable()
    if current["status"] != VISIT_PLANNED:
        if current["status"] == VISIT_DONE and body.get("status", VISIT_DONE) == VISIT_DONE:
            return {"visit": _visit_view(current), "replayed": True, "still_open": await _still_open(db, current)}
        raise _changed("visit_not_planned", "This visit is already finished.")
    status = body.get("status", VISIT_DONE)
    if status not in (VISIT_DONE, VISIT_CANCELLED):
        raise _bad("status must be done or cancelled.")
    completion = {"status": status, "note": _text(body.get("note"), "note", 2000), "by": _actor(user), "at": _now()}
    updated = await db[VISITS].find_one_and_update(
        {"id": visit_id, "barn_id": current["barn_id"], "version": version},
        {"$set": {"status": status, "completion": completion, "updated_at": _now()}, "$inc": {"version": 1}},
        projection={"_id": 0}, return_document=ReturnDocument.AFTER)
    if updated is None:
        raise _changed("visit_changed", "This visit changed. Review its current version.", _visit_view(current))
    return {"visit": _visit_view(updated), "replayed": False, "still_open": await _still_open(db, updated)}


async def _still_open(db, visit: Dict[str, Any]) -> List[str]:
    rows = await db[ISSUES].find({"barn_id": visit["barn_id"], "id": {"$in": visit["issue_ids"]},
                                  "status": {"$in": list(OPEN_STATES)}}, {"_id": 0, "id": 1}).to_list(MAX_VISIT_ISSUES)
    return [r["id"] for r in rows]
