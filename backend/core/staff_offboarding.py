"""Offboarding preview for one staff member (FF-22-R008), behind FACILITY_FEATURES=offboarding.

Read-only. For a staff member of this barn (current or not), management sees what they hold
and have given, the open work and scheduled duties that name them, and the current staff who
could take each over. Nothing is changed: suspending or ending an account stays with Identity
(admin portal suspend, account deletion), and reassignment stays with each module's own route.

What a suspension or an account end does to each grant is the founder's 25 Oct 2026 rule as the
modules enforce it (core/delegation.py, core/barn_grants.py, core/account_lifecycle.py,
core/turnout_plans.py, core/trainer_billing_authority.py); the preview only reports it:

* received grants are unusable while the holder cannot sign in, and end with the account;
* delegations, turnout designations and trainer billing grants they gave pause while they are
  suspended (the program refuses a suspended trainer: billing_responsibility.member_in_context);
* lesson cover and horse grants they gave keep running through a suspension and end with the account;
* invoice authority and draft preparation they gave follow the grantee and do not change.

``on_account_end`` is the account ending (deletion or disable), which is account-wide. Ending
someone's staff membership in one barn only is not built (Identity, 31 Oct): for second-barn
staff it would end their membership rows here; for home-barn staff it needs a founder rule.
"""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

from fastapi import HTTPException

from core import barn_scope, facility_features
from core.account_memberships import (MEMBERSHIP_STATUS_ACTIVE, MEMBERSHIP_STATUS_ENDED, PRINCIPAL_STATUS_PROJECTION,
                                      membership_status_for_user)
from core.permissions import STAFF_ASSIGNMENT_TARGET_ROLES

FEATURE = "offboarding"
LIMIT = 200
# What the preview and the apply say about open training enrollments. With TRAINING_FEATURES=enrollment_handover on
# (founder item 11a, 8 Nov 2026) management can't end them; once this trainer has left, the horse's owner can.
ENROLLMENTS_STAY = ("These stay in place. Ending their access doesn't end them.",
                    "This stays in place. Ending their access doesn't end it.")
ENROLLMENTS_OWNER_ENDS = (
    "These stay in place. Ending their access doesn't end them. Once they've left, only each horse's owner or a minor owner's guardian may end theirs.",
    "This stays in place. Ending their access doesn't end it. Once they've left, only the horse's owner or a minor owner's guardian may end it.")


def enrollments_note(one: bool = False) -> str:
    from core import training_features
    owner_ends = training_features.enabled(training_features.ENROLLMENT_HANDOVER)
    return (ENROLLMENTS_OWNER_ENDS if owner_ends else ENROLLMENTS_STAY)[1 if one else 0]
# What happens to an item when the account is suspended or ends.
UNUSABLE, PAUSED, KEEPS_RUNNING, UNCHANGED, ENDS = "unusable", "paused", "keeps_running", "unchanged", "ends"
OPEN_TASK_STATUSES_EXCLUDED = ("completed", "skipped", "cancelled")  # task_engine.TERMINAL_TASK_STATUSES
OPEN_STAFF_TASK = ("open", "in_progress", "blocked")
OPEN_HANDOFF = ("draft", "submitted")


def enabled() -> bool:
    return facility_features.enabled(FEATURE)


def _now() -> datetime:
    return datetime.now(timezone.utc)


async def _person(db, barn_id: str, staff_user_id: Any) -> Dict[str, Any]:
    """A staff member of this barn: home barn, or a facility membership here, in any status."""
    if not isinstance(staff_user_id, str) or not staff_user_id or len(staff_user_id) > 100:
        raise HTTPException(422, "staff_user_id names the staff member.")
    row = await db.users.find_one({"id": staff_user_id},
                                  {**PRINCIPAL_STATUS_PROJECTION, "full_name": 1, "role": 1, "barn_id": 1})
    role, here, status_here = None, "home_barn", None
    from core.barn_members import placed_at  # call time: harnesses stub core modules
    from core.tenancy import resolve_barn_id
    if row and resolve_barn_id(row) == barn_id:
        role = row.get("role")
    elif row:
        # Every staff row placed here, not the first active one: apply ends them all, and an ended row is reported.
        rows = await db.account_memberships.find(
            {"user_id": staff_user_id, "account_type": "facility", "source": {"$ne": "users_mirror"},
             "role": {"$in": sorted(STAFF_ASSIGNMENT_TARGET_ROLES)}, **placed_at(barn_id)},
            {"_id": 0, "role": 1, "membership_status": 1}).to_list(20)
        # An active staff membership here wins, then any that hasn't ended, whatever order they are read in.
        membership = next((m for m in rows if m.get("membership_status") == MEMBERSHIP_STATUS_ACTIVE),
                          next((m for m in rows if m.get("membership_status") != MEMBERSHIP_STATUS_ENDED), rows[0] if rows else {}))
        role, here, status_here = membership.get("role"), "second_barn", membership.get("membership_status")
    if not row or role not in STAFF_ASSIGNMENT_TARGET_ROLES:
        raise HTTPException(404, "No staff member of this barn has that id.")
    # A second-barn membership that is no longer active here is reported as it stands here; the
    # account's status elsewhere is not this barn's to read.
    status = status_here if status_here not in (None, MEMBERSHIP_STATUS_ACTIVE) else membership_status_for_user(row)
    return {"id": row["id"], "name": row.get("full_name") or "Member", "role": role, "membership_here": here,
            "membership_status": status, "current": status == MEMBERSHIP_STATUS_ACTIVE}


def _item(kind: str, row: Dict[str, Any], label: str, on_suspend: str, on_account_end: str, **extra) -> Dict[str, Any]:
    return {"kind": kind, "id": row.get("id"), "label": label, "on_suspend": on_suspend,
            "on_account_end": on_account_end, **extra}


async def _find(db, collection: str, query: Dict[str, Any], cut: set) -> List[Dict[str, Any]]:
    """Newest records first, at most LIMIT; a collection with more is named in ``cut``."""
    rows = await db[collection].find(query).sort("_id", -1).to_list(LIMIT + 1)
    if len(rows) > LIMIT:
        cut.add(collection)
    return [{k: v for k, v in r.items() if k != "_id"} for r in rows[:LIMIT]]


async def _access(db, barn_id: str, uid: str, cut: set) -> Dict[str, List[Dict[str, Any]]]:
    from core import barn_grants, delegation, leasee_grants, trainer_authority, trainer_billing_authority as billing, \
        trainer_clients, turnout_plans
    now = _now().isoformat()
    received, given = [], []
    for g in await _find(db, barn_grants.COLLECTION, {"barn_id": barn_id, "grantee_user_id": uid,
                                                      "status": {"$in": list(barn_grants._OPEN)}}, cut):
        received.append(_item("staff_grant", g, g.get("kind") or "staff grant", UNUSABLE, ENDS, status=g.get("status")))
    for g in await _find(db, barn_grants.COLLECTION, {"barn_id": barn_id, "grantor_user_id": uid,
                                                      "status": {"$in": list(barn_grants._OPEN)}}, cut):
        cover = g.get("kind") == barn_grants.LESSON_COVER
        given.append(_item("staff_grant", g, g.get("kind") or "staff grant", KEEPS_RUNNING if cover else UNCHANGED,
                           ENDS if cover else UNCHANGED, grantee_user_id=g.get("grantee_user_id"), status=g.get("status")))
    for g in await _find(db, billing.GRANTS, {"barn_id": barn_id, "grantee_user_id": uid, "status": "active"}, cut):
        received.append(_item("trainer_billing_grant", g, "trainer billing actions", UNUSABLE, ENDS))
    for g in await _find(db, billing.GRANTS, {"barn_id": barn_id, "grantor_user_id": uid, "status": "active"}, cut):
        given.append(_item("trainer_billing_grant", g, "trainer billing actions", PAUSED, ENDS,
                           grantee_user_id=g.get("grantee_user_id")))
    # FF-04-R004: an offer not yet answered is listed too while its end is ahead, as an active delegation is (an
    # account end ends it), marked with its status.
    live = {"barn_id": barn_id, "status": {"$in": list(delegation.OPEN_STATUSES)}, "ends_at": {"$gt": now}}
    offer = lambda g: {"status": "pending"} if g.get("status") == "pending" else {}  # noqa: E731
    for g in await _find(db, delegation.COLLECTION, {**live, "to_user_id": uid}, cut):
        received.append(_item("delegation", g, "delegated capabilities", UNUSABLE, ENDS,
                              capabilities=g.get("capabilities") or [], **offer(g)))
    for g in await _find(db, delegation.COLLECTION, {**live, "from_user_id": uid}, cut):
        given.append(_item("delegation", g, "delegated capabilities", PAUSED, ENDS, grantee_user_id=g.get("to_user_id"),
                           capabilities=g.get("capabilities") or [], **offer(g)))
    horse_open = {"$in": [leasee_grants.STATUS_ACTIVE, leasee_grants.STATUS_PENDING]}
    for g in await _find(db, leasee_grants.COLLECTION, {"barn_id": barn_id, "grantee_user_id": uid, "status": horse_open}, cut):
        received.append(_item("horse_grant", g, g.get("grant_type") or "horse grant", UNUSABLE, ENDS,
                              horse_id=g.get("horse_id")))
    for g in await _find(db, leasee_grants.COLLECTION, {"barn_id": barn_id, "granted_by_user_id": uid,
                                                        "status": horse_open}, cut):
        given.append(_item("horse_grant", g, g.get("grant_type") or "horse grant", KEEPS_RUNNING, ENDS,
                           grantee_user_id=g.get("grantee_user_id"), horse_id=g.get("horse_id")))
    for g in await _find(db, "horse_provider_assignments", {"barn_id": barn_id, "provider_user_id": uid,
                                                            "status": "active"}, cut):
        received.append(_item("provider_assignment", g, "care provider for a horse", UNUSABLE, ENDS,
                              horse_id=g.get("horse_id")))
    for g in await _find(db, trainer_authority.GRANTS, {"barn_id": barn_id, "trainer_user_id": uid, "active": True}, cut):
        received.append(_item("trainer_horse_grant", g, trainer_authority.KINDS.get(g.get("kind")) or "horse owner's permission",
                              UNUSABLE, ENDS, horse_id=g.get("horse_id")))
    for g in await _find(db, trainer_clients.LINKS, {"barn_id": barn_id, "trainer_user_id": uid, "live": True}, cut):
        received.append(_item("trainer_client_link", g, f"Client: {g.get('client_name') or 'a horse owner'}", UNUSABLE, ENDS,
                              client_user_id=g.get("client_user_id"), state=g.get("state")))
    for g in await _find(db, turnout_plans.DESIGNEES, {"barn_id": barn_id, "user_id": uid, "revoked_at": None}, cut):
        received.append(_item("turnout_designation", {"id": g.get("designated_by")}, "turnout planning", UNUSABLE, ENDS,
                              designated_by=g.get("designated_by")))
    for g in await _find(db, turnout_plans.DESIGNEES, {"barn_id": barn_id, "designated_by": uid, "revoked_at": None}, cut):
        given.append(_item("turnout_designation", {"id": g.get("user_id")}, "turnout planning", PAUSED, ENDS,
                           grantee_user_id=g.get("user_id")))
    return {"received": received, "given": given}


def _any(clauses: List[Dict[str, Any]]) -> Dict[str, Any]:
    return {"$or": clauses}


async def _work(db, barn_id: str, uid: str, cut: set) -> List[Dict[str, Any]]:
    from core import facility_maintenance as fm, training_event_duties as ted
    from routes.backlog import _staff_handoff_clauses, _staff_task_clauses
    out = []
    for t in await _find(db, "tasks", {"barn_id": barn_id, "assignee_user_id": uid,
                                       "status": {"$nin": list(OPEN_TASK_STATUSES_EXCLUDED)}}, cut):
        out.append({"kind": "task", "id": t.get("id"), "label": t.get("title") or "Task", "status": t.get("status"),
                    "scheduled_at": t.get("scheduled_at"), "reassign": "POST /tasks/{id}/reassign"})
    for t in await _find(db, "task_templates", {"barn_id": barn_id, "default_assignee_user_id": uid,
                                                "active": {"$ne": False}}, cut):
        out.append({"kind": "task_template", "id": t.get("id"), "label": t.get("title") or "Routine",
                    "status": "default assignee", "reassign": "edit the routine's default assignee"})
    for t in await _find(db, "staff_task_assignments", {"barn_id": barn_id, "archived_at": {"$exists": False},
                                                        "data.status": {"$in": list(OPEN_STAFF_TASK)},
                                                        **_any(_staff_task_clauses(uid))}, cut):
        data = t.get("data") or {}
        out.append({"kind": "staff_task", "id": t.get("id"), "label": data.get("title") or "Task",
                    "status": data.get("status"), "due": data.get("due_at"), "reassign": "edit the task assignment"})
    for t in await _find(db, "shift_handoff_reports", {"barn_id": barn_id, "archived_at": {"$exists": False},
                                                       "data.status": {"$in": list(OPEN_HANDOFF)},
                                                       **_any(_staff_handoff_clauses(uid))}, cut):
        data = t.get("data") or {}
        side = "outgoing" if uid in (data.get("outgoing_staff_user_id"), *(data.get("outgoing_staff_user_ids") or [])) \
            else "incoming"
        out.append({"kind": "handoff", "id": t.get("id"), "label": f"Shift handoff ({side})",
                    "status": data.get("status"), "reassign": "complete or review the handoff"})
    for t in await _find(db, fm.ISSUES, {"barn_id": barn_id, "assignee.user_id": uid,
                                         "status": {"$in": list(fm.OPEN_STATES)}}, cut):
        target = t.get("target") or {}
        out.append({"kind": "maintenance_issue", "id": t.get("id"), "label": target.get("label") or "Maintenance issue",
                    "status": t.get("status"), "reassign": "assign the issue to someone else"})
    for d in await _find(db, ted.DUTIES, {"barn_id": barn_id, "sections.items": {"$elemMatch": {
            "assignee.user_id": uid, "status": ted.OPEN}}}, cut):
        for section in d.get("sections") or []:
            for i in section.get("items") or []:
                if (i.get("assignee") or {}).get("user_id") == uid and i.get("status") == ted.OPEN:
                    out.append({"kind": "event_duty", "id": i.get("id"), "label": i.get("label") or "Event duty",
                                "status": i.get("status"), "event_id": d.get("event_id"),
                                "reassign": "assign the duty to someone else"})
    return out


def _date_of(value: Any) -> Optional[str]:
    text = str(value or "").strip()
    try:
        return datetime.fromisoformat(text[:10]).date().isoformat()
    except ValueError:
        return None


async def _schedule(db, barn_id: str, uid: str, cut: set) -> List[Dict[str, Any]]:
    from routes.backlog import _staff_shift_clauses, _staff_time_clock_clauses
    since = (_now() - timedelta(days=1)).date().isoformat()  # barn time zones differ by at most a day
    out = []
    for s in await _find(db, "staff_shifts", {"barn_id": barn_id, "archived_at": {"$exists": False},
                                              **_any(_staff_shift_clauses(uid))}, cut):
        data = s.get("data") or {}
        day = _date_of(data.get("shift_end")) or _date_of(data.get("shift_start"))
        if day is not None and day < since:
            continue  # history; it stays as recorded
        out.append({"kind": "shift", "id": s.get("id"), "start": data.get("shift_start"), "end": data.get("shift_end"),
                    "area": data.get("area"), "time_readable": day is not None})
    for e in await _find(db, "time_clock_entries", {"barn_id": barn_id, "archived_at": {"$exists": False},
                                                    "data.clock_out": {"$in": [None, ""]},
                                                    **_any(_staff_time_clock_clauses(uid))}, cut):
        out.append({"kind": "open_time_entry", "id": e.get("id"), "start": (e.get("data") or {}).get("clock_in")})
    return out


async def _enrollments(db, barn_id: str, uid: str, cut: set) -> List[Dict[str, Any]]:
    """Training enrollments still open with this person: never ended here, because ending one touches neither billing
    nor the owner, and a horse may need a new trainer rather than an end. Management decides each (Training, 4 Nov 2026),
    or, with TRAINING_FEATURES=enrollment_handover on, the horse's owner (founder item 11a, 8 Nov 2026)."""
    from core import training_programs as tp
    today = _now().date().isoformat()
    theirs = [p["id"] for p in await db[tp.PROGRAMS].find({"barn_id": barn_id, "trainer_user_id": uid},
                                                          {"_id": 0, "id": 1}).to_list(None)]
    rows = await _find(db, tp.ENROLLMENTS, {
        "barn_id": barn_id, "state": {"$in": [tp.PROPOSED, tp.ACCEPTED]},
        "$and": [{"$or": [{"trainer_user_id": uid}, {"trainer_user_id": {"$in": [None, ""]}, "program_id": {"$in": theirs}}]},
                 {"$or": [{"effective_to": None}, {"effective_to": {"$gte": today}}]}]}, cut)
    programs = {p["id"]: p for p in await db[tp.PROGRAMS].find(
        {"id": {"$in": sorted({r.get("program_id") for r in rows if r.get("program_id")})}}, {"_id": 0}).to_list(None)}
    horses = {h["id"]: h.get("name") for h in await db.horses.find(
        {"id": {"$in": sorted({r.get("horse_id") for r in rows if r.get("horse_id")})}}, {"_id": 0, "id": 1, "name": 1}).to_list(None)}
    out = []
    for r in rows:
        program = programs.get(r.get("program_id")) or {}
        program_name = (program.get("terms") or {}).get("name") or program.get("name") or "Training program"
        horse_name = horses.get(r.get("horse_id")) or "Horse"
        out.append({"kind": "training_enrollment", "id": r.get("id"), "label": f"{program_name}: {horse_name}",
                    "program_id": r.get("program_id"), "program_name": program_name, "horse_id": r.get("horse_id"),
                    "horse_name": horse_name, "state": r.get("state"), "effective_from": r.get("effective_from"),
                    "effective_to": r.get("effective_to")})
    return out


async def _candidates(db, barn_id: str, uid: str) -> List[Dict[str, Any]]:
    """Current staff of this barn who could take work over (the maintenance people list, without permissions)."""
    from core.facility_maintenance import MEMBERSHIPS, barn_principal
    roles = sorted(STAFF_ASSIGNMENT_TARGET_ROLES)
    home = await db.users.find({"barn_id": barn_id, "role": {"$in": roles}}, {"_id": 0, "id": 1}).to_list(500)
    guests = await db[MEMBERSHIPS].find(
        {"membership_status": "active", "account_type": "facility", "source": {"$ne": "users_mirror"},
         "role": {"$in": roles}, "$or": [{"barn_id": barn_id}, {"account_id": barn_id}]},
        {"_id": 0, "user_id": 1}).to_list(500)
    out = []
    for person_id in dict.fromkeys([r.get("id") for r in home] + [g.get("user_id") for g in guests]):
        if person_id == uid:
            continue
        person = await barn_principal(db, barn_id, person_id)
        if person and person["role"] in STAFF_ASSIGNMENT_TARGET_ROLES:
            out.append({"id": person["id"], "name": person["name"], "role": person["role"]})
    return sorted(out, key=lambda p: p["name"])


async def people(db, user: Dict[str, Any], barn_id: str) -> List[Dict[str, Any]]:
    """Whom management can offboard here: everyone _person admits who hasn't ended, so a suspended person is listed, and
    someone with a staff row after an earlier non-staff one, as apply ends every staff row. Never the person asking."""
    barn_scope.require_barn_management(user, "Only barn management may offboard staff.")
    from core.barn_members import _home_query, placed_at  # call time: harnesses stub core modules
    from core.tenancy import resolve_barn_id
    roles = sorted(STAFF_ASSIGNMENT_TARGET_ROLES)
    home = await db.users.find({**_home_query(barn_id), "role": {"$in": roles}}, {"_id": 0, "id": 1, "barn_id": 1}).to_list(None)
    rows = await db.account_memberships.find(
        {"account_type": "facility", "source": {"$ne": "users_mirror"}, "role": {"$in": roles},
         "membership_status": {"$ne": MEMBERSHIP_STATUS_ENDED}, **placed_at(barn_id)}, {"_id": 0, "user_id": 1}).to_list(None)
    ids = {r["id"] for r in home if r.get("id") and resolve_barn_id(r) == barn_id} | {r["user_id"] for r in rows if r.get("user_id")}
    out = []
    for uid in sorted(ids - {user.get("id")}):
        try:
            person = await _person(db, barn_id, uid)
        except HTTPException:  # a row for someone whose home role here isn't staff: _person is the rule
            continue
        if person["membership_status"] != MEMBERSHIP_STATUS_ENDED:
            out.append({k: person[k] for k in ("id", "name", "role", "membership_here", "membership_status")})
    return sorted(out, key=lambda p: p["name"])


async def preview(db, user: Dict[str, Any], barn_id: str, staff_user_id: Any) -> Dict[str, Any]:
    barn_scope.require_barn_management(user, "Only barn management may preview offboarding.")
    person = await _person(db, barn_id, staff_user_id)
    uid = person["id"]
    cut: set = set()
    access = await _access(db, barn_id, uid, cut)
    work = await _work(db, barn_id, uid, cut)
    schedule = await _schedule(db, barn_id, uid, cut)
    enrollments = await _enrollments(db, barn_id, uid, cut)
    # What was reviewed: apply refuses if any listed item has changed since (FF-22-R008 apply).
    listed = sorted([[i["kind"], str(i.get("id")), i.get("on_suspend")] for i in access["received"] + access["given"]]
                    + [[w["kind"], str(w.get("id")), str(w.get("status"))] for w in work]
                    + [[s["kind"], str(s.get("id")), str(s.get("start"))] for s in schedule]
                    + [[e["kind"], str(e.get("id")), str(e.get("state"))] for e in enrollments])
    version = hashlib.sha256(json.dumps([person["membership_status"], listed]).encode()).hexdigest()[:24]
    return {
        "person": person,
        "preview_version": version,
        "access": access,
        "open_work": work,
        "scheduled": schedule,
        "enrollments": enrollments,
        "enrollments_note": enrollments_note(),
        "replacement_candidates": await _candidates(db, barn_id, uid),
        "counts": {"received": len(access["received"]), "given": len(access["given"]),
                   "open_work": len(work), "scheduled": len(schedule)},
        "limit_per_kind": LIMIT,
        "truncated": sorted(cut),  # collections with more than LIMIT matching records: newest shown
        "changes_nothing": True,
        "not_built": {"effective_time": "Applying at a later effective time is not built; apply runs now."},
    }
