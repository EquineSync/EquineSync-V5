"""core/community_help.py — community help (founder decisions, 4–5 Sep and 8 Sep 2026).

Community help is an opt-in mode that lets riders, participants (rider
accounts), and horse owners help with **routine husbandry** across every
horse it covers — not just their own — with every reported action routed to
staff for approval before it counts.

The founder's boundaries, all of which this module enforces structurally:

* **Scope is routine husbandry only**: water refills, mucking, turnout
  placement/return, blanketing, morning/evening feed, hay-net refills.
  Medication, vet, farrier, and rehab tasks are never community-eligible
  (``is_community_help_eligible``), and community help never creates a
  medication, health, or incident record — the only collections it writes
  are its own (settings, members, reports, alerts), the inbox
  (``notifications``), the audit trail, and, on **staff approval only**, the
  task engine's own completion path.

* **Two independent opt-in switches**: a barn admin/manager can enable it
  facility-wide; a trainer can independently enable it for their own roster.
  Members opt themselves in on top of that. Nothing is visible to anyone
  until both a program switch and the member's own switch are on.

* **Pending community review**: a member's report is a *report*, not a
  completion. It lands as ``pending_community_review`` on the task engine
  (``tasks.community_review_state``) and does not touch the horse's official
  record until a trainer, barn manager, or barn admin approves it, at which
  point the approval runs the ordinary ``TaskEngine.complete_task`` path as
  the reviewer — so the completion, evidence, timeline event, and category
  hooks are the same ones a staff completion produces.

* **Alerts are escalations, never records**: a member may send an alert to
  the horse's assigned trainer, or to the barn admin/manager when no trainer
  is assigned, noting an observed injury, issue, or work-order item. The
  alert lands in the recipients' notification queue and the review queue,
  requires acknowledgement, and escalates to the barn admin/manager after
  24 hours unacknowledged (``run_community_help_escalation_tick``). It never
  writes a health, incident, or care record itself.

* **Staged automation** (cutover plan §4.5): the escalation tick is shared
  by a manual endpoint and a background loop gated by
  ``DISABLE_COMMUNITY_HELP_ESCALATION``, the same shape as the dunning tick,
  so the loop can stay off for the first two weeks after launch while the
  manual pass still works.
"""
from __future__ import annotations

import os
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple

from core import audit

# --- vocabulary -----------------------------------------------------------

# Task-engine categories that are routine husbandry by definition.
ROUTINE_TASK_CATEGORIES: Set[str] = {"feed", "turnout_out", "turnout_in", "stall_clean"}
# A `custom` task is routine husbandry only when it declares one of these
# in its payload (staff set this on the template/task; nothing else counts).
ROUTINE_CUSTOM_TYPES: Set[str] = {
    "water_refill", "hay_net_refill", "blanketing", "mucking",
    "turnout_placement", "turnout_return",
}
# Never community-eligible, whatever the payload says.
EXCLUDED_TASK_CATEGORIES: Set[str] = {"medication", "vet", "farrier", "rehab"}

MEMBER_ROLES: Set[str] = {"rider", "horse_owner", "parent"}
REVIEWER_ROLES: Set[str] = {"admin", "barn_manager", "trainer"}
ESCALATION_ROLES: Set[str] = {"admin", "barn_manager"}

ALERT_KINDS: Set[str] = {"injury", "issue", "work_order"}
REPORT_OUTCOMES: Set[str] = {"done", "partial"}

REPORT_PENDING = "pending_community_review"
REPORT_APPROVED = "approved"
REPORT_REJECTED = "rejected"
# FD-2026-10-09-52 (F-35-10): staff completed the task before the review.
REPORT_SUPERSEDED = "superseded_by_staff"

ALERT_OPEN = "open"
ALERT_ACKNOWLEDGED = "acknowledged"

ALERT_ROUTE_TRAINER = "trainer"
ALERT_ROUTE_BARN_ADMIN = "barn_admin"

ESCALATION_HOURS = 24

SETTINGS_COLLECTION = "community_help_settings"
MEMBERS_COLLECTION = "community_help_members"
REPORTS_COLLECTION = "community_help_reports"
ALERTS_COLLECTION = "community_help_alerts"
# FF-23-R003: one row per task naming the report that holds its review slot.
SLOTS_COLLECTION = "community_help_task_slots"
SLOT_WRITE_GRACE = timedelta(minutes=1)

# The only collections community help ever writes. Pinned by tests: a
# medication, health, or incident collection must never appear here.
WRITE_COLLECTIONS: Set[str] = {
    SETTINGS_COLLECTION, MEMBERS_COLLECTION, REPORTS_COLLECTION, ALERTS_COLLECTION, SLOTS_COLLECTION,
    "notifications", "audit_log",
    # Written by the task engine on staff approval only (see approve_report):
    "tasks", "task_completions", "task_events", "task_evidence",
}

TERMINAL_TASK_STATUSES = {"completed", "skipped", "cancelled"}


# --- helpers --------------------------------------------------------------

def now_utc() -> datetime:
    return datetime.now(timezone.utc)


def iso(dt: datetime) -> str:
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).isoformat()


def parse_iso(value: str) -> datetime:
    dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def new_id() -> str:
    return str(uuid.uuid4())


def _role(user: Optional[Dict[str, Any]]) -> str:
    return ((user or {}).get("role") or "").strip().lower()


def _name(user: Optional[Dict[str, Any]]) -> str:
    return (user or {}).get("full_name") or (user or {}).get("email") or "Community member"


def escalation_automation_enabled() -> bool:
    """True when the background escalation loop is allowed to run. Off
    means only the manual pass (``POST /community-help/escalations/run``)
    escalates — the staged-automation posture for the first two weeks."""
    return os.environ.get("DISABLE_COMMUNITY_HELP_ESCALATION", "").lower() not in ("1", "true", "yes")


def is_member_role(user: Dict[str, Any]) -> bool:
    return _role(user) in MEMBER_ROLES


def is_reviewer_role(user: Dict[str, Any]) -> bool:
    return _role(user) in REVIEWER_ROLES


def is_community_help_eligible(task: Dict[str, Any]) -> bool:
    """Routine husbandry only. Medication/vet/farrier/rehab are never
    eligible; a `custom` task is eligible only when its payload names one
    of ROUTINE_CUSTOM_TYPES; a task staff explicitly excluded is not."""
    if not task:
        return False
    if task.get("community_help_excluded"):
        return False
    category = (task.get("category") or "").strip().lower()
    if category in EXCLUDED_TASK_CATEGORIES:
        return False
    if category in ROUTINE_TASK_CATEGORIES:
        return True
    if category == "custom":
        payload = task.get("payload") or {}
        return (payload.get("routine_care_type") or "").strip().lower() in ROUTINE_CUSTOM_TYPES
    return False


# --- program settings -------------------------------------------------------

def _settings_doc(barn_id: str, scope: str, trainer_user_id: Optional[str] = None) -> Dict[str, Any]:
    doc = {"id": new_id(), "barn_id": barn_id, "scope": scope, "enabled": False,
           "updated_at": None, "updated_by_user_id": None, "history": []}
    if trainer_user_id:
        doc["trainer_user_id"] = trainer_user_id
    return doc


async def facility_settings(db, barn_id: str) -> Dict[str, Any]:
    row = await db[SETTINGS_COLLECTION].find_one({"barn_id": barn_id, "scope": "facility"}, {"_id": 0})
    return row or _settings_doc(barn_id, "facility")


async def trainer_settings(db, barn_id: str, trainer_user_id: str) -> Dict[str, Any]:
    row = await db[SETTINGS_COLLECTION].find_one(
        {"barn_id": barn_id, "scope": "trainer", "trainer_user_id": trainer_user_id}, {"_id": 0},
    )
    return row or _settings_doc(barn_id, "trainer", trainer_user_id)


async def enabled_trainer_programs(db, barn_id: str) -> List[Dict[str, Any]]:
    rows = await db[SETTINGS_COLLECTION].find(
        {"barn_id": barn_id, "scope": "trainer", "enabled": True}, {"_id": 0},
    ).to_list(500)
    return rows


async def set_program_enabled(db, *, barn_id: str, scope: str, enabled: bool, actor: Dict[str, Any],
                              trainer_user_id: Optional[str] = None, request=None,
                              now: Optional[datetime] = None) -> Dict[str, Any]:
    """Flip the facility-wide or a trainer's roster switch. Every change is
    appended to the row's own history and to the audit trail."""
    current = (await trainer_settings(db, barn_id, trainer_user_id) if scope == "trainer"
               else await facility_settings(db, barn_id))
    ts = iso(now or now_utc())
    changed = bool(current.get("enabled")) != bool(enabled)
    entry = {"enabled": bool(enabled), "at": ts, "by_user_id": actor.get("id"), "by_role": _role(actor)}
    history = list(current.get("history") or [])
    if changed:
        history.append(entry)
    doc = {**current, "enabled": bool(enabled), "updated_at": ts, "updated_by_user_id": actor.get("id"),
           "history": history}
    query = {"barn_id": barn_id, "scope": scope}
    if scope == "trainer":
        query["trainer_user_id"] = trainer_user_id
        doc["trainer_user_id"] = trainer_user_id
        doc["trainer_name"] = _name(actor) if actor.get("id") == trainer_user_id else doc.get("trainer_name")
    await db[SETTINGS_COLLECTION].update_one(query, {"$set": doc}, upsert=True)
    if changed:
        await audit.record(
            action=f"community_help.settings.{scope}_changed", user=actor, request=request,
            barn_id=barn_id, resource_type="community_help_settings", resource_id=doc["id"],
            metadata={"scope": scope, "enabled": bool(enabled), "trainer_user_id": trainer_user_id},
        )
    return doc


# --- membership --------------------------------------------------------------

async def membership_for(db, barn_id: str, user: Dict[str, Any]) -> Dict[str, Any]:
    row = await db[MEMBERS_COLLECTION].find_one({"barn_id": barn_id, "user_id": user.get("id")}, {"_id": 0})
    if row:
        return row
    return {"id": None, "barn_id": barn_id, "user_id": user.get("id"), "role": _role(user),
            "opted_in": False, "opted_in_at": None, "opted_out_at": None}


async def set_membership(db, *, barn_id: str, user: Dict[str, Any], opted_in: bool,
                         request=None, now: Optional[datetime] = None) -> Dict[str, Any]:
    ts = iso(now or now_utc())
    current = await membership_for(db, barn_id, user)
    doc = {**current, "id": current.get("id") or new_id(), "role": _role(user), "opted_in": bool(opted_in),
           "updated_at": ts}
    if opted_in:
        doc["opted_in_at"] = ts
    else:
        doc["opted_out_at"] = ts
    await db[MEMBERS_COLLECTION].update_one(
        {"barn_id": barn_id, "user_id": user.get("id")}, {"$set": doc}, upsert=True,
    )
    if bool(current.get("opted_in")) != bool(opted_in):
        await audit.record(
            action="community_help.member.opted_in" if opted_in else "community_help.member.opted_out",
            user=user, request=request, barn_id=barn_id,
            resource_type="community_help_member", resource_id=doc["id"], metadata={"role": _role(user)},
        )
    return doc


# --- scope resolution ----------------------------------------------------------

async def trainer_roster_horse_ids(db, barn_id: str, trainer_user_id: str, purpose: str = "adjust") -> Set[str]:
    """The horses a trainer's roster covers: horses assigned to the trainer
    plus horses on that trainer's lessons and training rows — the same
    resolution routes/trainer_operating_center.py uses for the trainer's
    own view. With FACILITY_FEATURES=trainer_authority on, the founder's C72
    grounds instead (core/trainer_authority.roster); ``purpose`` "recommend"
    there also counts the owner's recommend opt-in."""
    from core import trainer_authority
    if trainer_authority.enabled():
        return await trainer_authority.roster(db, barn_id, trainer_user_id, purpose)
    horse_ids: Set[str] = set()
    trainer_clause = {"$or": [{"trainer_id": trainer_user_id}, {"trainer_user_id": trainer_user_id}]}
    for coll in ("lessons", "training"):
        rows = await db[coll].find({"barn_id": barn_id, **trainer_clause}, {"_id": 0, "horse_id": 1}).to_list(1000)
        horse_ids.update(r.get("horse_id") for r in rows if r.get("horse_id"))
    horses = await db.horses.find({"barn_id": barn_id, **trainer_clause}, {"_id": 0, "id": 1}).to_list(1000)
    horse_ids.update(h.get("id") for h in horses if h.get("id"))
    return horse_ids


async def member_horse_ids(db, barn_id: str, user: Dict[str, Any], *, writing: bool = False) -> Set[str]:
    """Horses a member is personally connected to: owned, ridden (directly
    or through their rider record), or, for a guardian, ridden by a rider
    they are linked to or owned by a known minor they stand for. A minor owner
    reads as an owner; to report or raise (``writing``), an owner's horse counts
    through ``may_write_as_owner``, so never a minor alone (founder C103)."""
    user_id = user.get("id")
    ids: Set[str] = set()
    rider_ids: Set[str] = {user_id}
    riders = await db.riders.find({"barn_id": barn_id, "user_id": user_id}, {"_id": 0, "id": 1}).to_list(50)
    rider_ids.update(r.get("id") for r in riders if r.get("id"))
    if _role(user) == "parent":
        from core.care_item_instructions import guardian_stands_for_minor
        links = await db.guardian_links.find(
            {"barn_id": barn_id, "guardian_user_id": user_id}, {"_id": 0, "student_profile_id": 1},
        ).to_list(100)
        student_ids = sorted({link["student_profile_id"] for link in links if link.get("student_profile_id")})
        if student_ids:
            students = await db.student_profiles.find(
                {"barn_id": barn_id, "id": {"$in": student_ids}}, {"_id": 0, "id": 1, "linked_user_id": 1, "rider_id": 1},
            ).to_list(100)
            for s in students:
                # Lead, 1 Nov: every row is read, so a suspended or disputed one outweighs a clean duplicate.
                if not await guardian_stands_for_minor(db, user_id, {"student_profile_id": s["id"]}):
                    continue
                for key in ("linked_user_id", "rider_id"):
                    if s.get(key):
                        rider_ids.add(s[key])
    from core.care_item_instructions import guardian_horse_ids
    from core.horse_scope import fenced_horse_ids
    from core.leasee_grants import OWNER_FIELDS, OWNER_LIST_FIELDS, a_minor_guardian, is_owner_of, may_write_as_owner, owner_clause
    horses = await db.horses.find(
        {"barn_id": barn_id, "$or": [*owner_clause(user_id)["$or"], {"rider_id": {"$in": sorted(rider_ids)}}]},
        {"_id": 0, "id": 1, "barn_id": 1, "rider_id": 1, **{field: 1 for field in (*OWNER_FIELDS, *OWNER_LIST_FIELDS)}},
    ).to_list(1000)
    for horse in horses:
        owned = await may_write_as_owner(db, user, horse) if writing else is_owner_of(user, horse)
        if owned or horse.get("rider_id") in rider_ids:
            ids.add(horse.get("id"))
    # The link decides, not the role (C104). With guardian_never_minor on, a known minor doesn't act as an owner through one,
    # though they read (C103; founder 8 Nov, #1191 option C).
    if not (writing and await a_minor_guardian(db, user_id, barn_id)):
        ids.update(await guardian_horse_ids(db, user, barn_id, known_only=True))
    ids.difference_update(await fenced_horse_ids(db, user, barn_id))           # FD-27: a guardian isn't an owner, so it reaches them
    ids.discard(None)
    return ids


async def resolve_member_scope(db, barn_id: str, user: Dict[str, Any], *, writing: bool = False) -> Dict[str, Any]:
    scope = await _program_scope(db, barn_id, user, writing=writing)
    from core import community_help_programs as programs
    if programs.enabled():
        # FF-23-R001 (help_programs): only the programs that admitted the member count.
        scope = await programs.apply_admission(db, barn_id, user, scope)
    return scope


async def resolve_alert_scope(db, barn_id: str, user: Dict[str, Any], *, writing: bool = False) -> Dict[str, Any]:
    """Scope for raising an alert: B31 (founder, 27 Oct) needs only opting in, so
    admission (help_programs) does not narrow it. Tasks and reports keep
    ``resolve_member_scope``. The board, the alert route and the care editor all use this."""
    return await _program_scope(db, barn_id, user, writing=writing)


async def _program_scope(db, barn_id: str, user: Dict[str, Any], *, writing: bool = False) -> Dict[str, Any]:
    """What a member may see.

    ``mode`` is one of:
      * ``not_eligible`` — not a rider/owner/parent account;
      * ``off`` — no program switch is on for this member (facility off and
        no enabled trainer whose roster includes them);
      * ``not_opted_in`` — a program covers them but they have not opted in;
      * ``facility`` — facility-wide: every eligible task in the barn;
      * ``trainer`` — one or more trainers' rosters: only tasks linked to a
        roster horse (``horse_ids``).
    """
    if not is_member_role(user):
        return {"mode": "not_eligible", "horse_ids": None, "trainer_user_ids": [], "opted_in": False}
    membership = await membership_for(db, barn_id, user)
    opted_in = bool(membership.get("opted_in"))
    facility = await facility_settings(db, barn_id)
    # FD-27: a person the owner removed from a horse stays off it, whatever else a program covers.
    from core.horse_scope import fenced_horse_ids
    fenced = await fenced_horse_ids(db, user, barn_id)
    if facility.get("enabled"):
        return {"mode": "facility" if opted_in else "not_opted_in", "covered_by": "facility",
                "horse_ids": None, "trainer_user_ids": [], "opted_in": opted_in, "fenced_horse_ids": fenced}
    programs = await enabled_trainer_programs(db, barn_id)
    if not programs:
        return {"mode": "off", "horse_ids": None, "trainer_user_ids": [], "opted_in": opted_in}
    mine = await member_horse_ids(db, barn_id, user, writing=writing)
    covered: Set[str] = set()
    trainers: List[str] = []
    for program in programs:
        trainer_id = program.get("trainer_user_id")
        if not trainer_id:
            continue
        roster = await trainer_roster_horse_ids(db, barn_id, trainer_id)
        if roster & mine:
            covered |= roster
            trainers.append(trainer_id)
    if not trainers:
        return {"mode": "off", "horse_ids": None, "trainer_user_ids": [], "opted_in": opted_in}
    return {"mode": "trainer" if opted_in else "not_opted_in", "covered_by": "trainer",
            "horse_ids": sorted(covered - set(fenced)), "trainer_user_ids": trainers, "opted_in": opted_in,
            "fenced_horse_ids": fenced}


def scope_is_active(scope: Dict[str, Any]) -> bool:
    return scope.get("mode") in ("facility", "trainer")


def task_in_scope(scope: Dict[str, Any], task: Dict[str, Any]) -> bool:
    if not scope_is_active(scope):
        return False
    linked = set(task.get("linked_horse_ids") or [])
    if linked & set(scope.get("fenced_horse_ids") or []):
        return False
    if scope.get("horse_ids") is None:
        return True
    return bool(linked & set(scope["horse_ids"]))


def horse_in_scope(scope: Dict[str, Any], horse_id: str) -> bool:
    if not scope_is_active(scope) or horse_id in (scope.get("fenced_horse_ids") or []):
        return False
    if scope.get("horse_ids") is None:
        return True
    return horse_id in set(scope["horse_ids"])


# --- board ---------------------------------------------------------------------

async def board_tasks(db, barn_id: str, scope: Dict[str, Any], now: Optional[datetime] = None) -> List[Dict[str, Any]]:
    """Eligible, in-scope, non-terminal tasks for today plus any overdue
    carry-over: everything scheduled before the end of the barn's own day
    (core.barn_clock: the barn's zone, or the default zone for a barn with
    none), the day GET /tasks/today serves, not the UTC day. That read
    leaves an earlier day's informational tasks out of its carry-over,
    all but a dose (G-061); this one carries them. Filtered down to routine husbandry the
    member may report on."""
    if not scope_is_active(scope):
        return []
    # FF-01-R003 (#1749): by the UTC day a barn in US Central had tomorrow's work on its board from 6 pm, and a barn
    # ahead of UTC lacked the afternoon's in the morning. Imported at call time, as the dashboard's summary does.
    from core.barn_clock import barn_zone, local_day_bounds
    _start, end = local_day_bounds(now or now_utc(), await barn_zone(db, barn_id))
    rows = await db.tasks.find(
        {"barn_id": barn_id, "scheduled_at": {"$lt": iso(end)},
         "status": {"$nin": sorted(TERMINAL_TASK_STATUSES)}},
        {"_id": 0},
    ).sort("scheduled_at", 1).to_list(1000)
    out = []
    for task in rows:
        if not is_community_help_eligible(task) or not task_in_scope(scope, task):
            continue
        out.append(_board_task(task))
    return out


def _board_task(task: Dict[str, Any]) -> Dict[str, Any]:
    payload = task.get("payload") or {}
    return {
        "id": task.get("id"),
        "title": task.get("title"),
        "category": task.get("category"),
        "routine_care_type": payload.get("routine_care_type"),
        "linked_horse_ids": list(task.get("linked_horse_ids") or []),
        "linked_location_id": task.get("linked_location_id"),
        "scheduled_at": task.get("scheduled_at"),
        "window_start": task.get("window_start"),
        "window_end": task.get("window_end"),
        "priority": task.get("priority"),
        "status": task.get("status"),
        "community_review_state": task.get("community_review_state"),
        "community_report_id": task.get("community_report_id"),
        "notes": task.get("notes"),
    }


# --- notifications (inbox queue) ------------------------------------------------

async def notify_users(db, user_ids: Iterable[str], *, event_type: str, title: str, summary: str,
                       resource_id: str, task_id: Optional[str] = None,
                       horse_ids: Optional[List[str]] = None, now: Optional[datetime] = None,
                       barn_id: Optional[str] = None) -> int:
    """Append one inbox notification per recipient, in the exact document
    shape notifications.py's ``_deliver_inbox`` writes so the existing bell,
    unread counts, and mark-read routes work unchanged."""
    ts = iso(now or now_utc())
    count = 0
    for uid in dict.fromkeys(u for u in user_ids if u):
        from core import in_app_notices  # C47: the one in-app notice writer (call time)
        await in_app_notices.insert_one(db, {
            "id": new_id(),
            "user_id": uid,
            "event_id": resource_id,
            "event_type": event_type,
            "category": "community_help",
            "title": title,
            "summary": summary,
            "task_id": task_id,
            "subject_horse_ids": list(horse_ids or []),
            "occurred_at": ts,
            "read_at": None,
            "created_at": ts,
            **({"barn_id": barn_id} if barn_id else {}),  # names the barn for a second-barn reader
        })
        count += 1
    return count


async def barn_staff_ids(db, barn_id: str, roles: Iterable[str]) -> List[str]:
    from core.barn_members import member_ids  # home barn and second-barn memberships, current accounts (call time)
    return await member_ids(db, barn_id, roles)


async def assigned_trainer_id(db, barn_id: str, horse: Dict[str, Any]) -> Optional[str]:
    """The horse's assigned trainer, if that user exists as a trainer in the
    barn. A stale id on the horse row never routes an alert to nobody."""
    # trainer_id is the current trainer: every writer sets it (the horse page, a trainer move); a legacy
    # trainer_user_id counts only when no trainer_id is recorded (as core/care_lifecycle, C79).
    candidate = horse.get("trainer_id") or horse.get("trainer_user_id")
    if not candidate:
        return None
    return candidate if candidate in await barn_staff_ids(db, barn_id, ["trainer"]) else None


async def alert_recipients(db, barn_id: str, horse: Dict[str, Any]) -> Tuple[List[str], str]:
    trainer_id = await assigned_trainer_id(db, barn_id, horse)
    if trainer_id:
        return [trainer_id], ALERT_ROUTE_TRAINER
    return await barn_staff_ids(db, barn_id, ESCALATION_ROLES), ALERT_ROUTE_BARN_ADMIN


ALERT_NOT_SENT_TO_YOU = "This alert was not sent to you"
REVIEW_NOTE_MAX = 2000


def reviewer_barred(user: Dict[str, Any], report: Dict[str, Any]) -> Optional[str]:
    """Why this reviewer may not decide this report, or None (G1 WS-E, HLF-118)."""
    if report.get("reported_by_user_id") == user["id"]:
        return "The reporter cannot review their own report"
    if user["id"] in (report.get("recused_reviewer_ids") or []):
        return "You recused yourself from this report"
    if report.get("appeal") and report["appeal"].get("previous_reviewer_user_id") == user["id"]:
        return "An appeal is reviewed by someone other than the first reviewer"
    return None


def may_acknowledge(user: Dict[str, Any], alert: Dict[str, Any]) -> bool:
    """Someone it was sent or escalated to, or any barn admin/manager. Other trainers see the alert and cannot."""
    sent_to = set(alert.get("recipient_user_ids") or []) | set(alert.get("escalation_recipient_user_ids") or [])
    return user["id"] in sent_to or _role(user) in ESCALATION_ROLES


# --- reports -----------------------------------------------------------------------

def build_report_doc(*, task: Dict[str, Any], member: Dict[str, Any], client_report_id: str,
                     outcome: str, notes: Optional[str], payload_actual: Dict[str, Any],
                     now: Optional[datetime] = None) -> Dict[str, Any]:
    ts = iso(now or now_utc())
    return {
        "id": new_id(),
        "barn_id": task.get("barn_id"),
        "task_id": task.get("id"),
        "task_title": task.get("title"),
        "task_category": task.get("category"),
        "linked_horse_ids": list(task.get("linked_horse_ids") or []),
        "client_report_id": client_report_id,
        "reported_by_user_id": member.get("id"),
        "reported_by_name": _name(member),
        "reported_by_role": _role(member),
        "reported_at": ts,
        "outcome": outcome,
        "notes": (notes or "").strip() or None,
        "payload_actual": dict(payload_actual or {}),
        "status": REPORT_PENDING,
        "reviewed_at": None,
        "reviewed_by_user_id": None,
        "review_note": None,
        "completion_id": None,
        "created_at": ts,
        "updated_at": ts,
    }


async def report_reviewer_ids(db, barn_id: str, task: Dict[str, Any]) -> List[str]:
    """Admins and barn managers, plus the assigned trainer of any linked horse."""
    ids = set(await barn_staff_ids(db, barn_id, ESCALATION_ROLES))
    horse_ids = list(task.get("linked_horse_ids") or [])
    if horse_ids:
        horses = await db.horses.find(
            {"barn_id": barn_id, "id": {"$in": horse_ids}}, {"_id": 0, "trainer_id": 1, "trainer_user_id": 1},
        ).to_list(100)
        for horse in horses:
            trainer_id = await assigned_trainer_id(db, barn_id, horse)
            if trainer_id:
                ids.add(trainer_id)
    return sorted(ids)


# --- escalation --------------------------------------------------------------------

async def run_community_help_escalation_tick(db, *, barn_id: Optional[str] = None,
                                             now: Optional[datetime] = None,
                                             hours: int = ESCALATION_HOURS) -> Dict[str, Any]:
    """Escalate every open alert unacknowledged for ``hours`` to the barn
    admin/manager. Shared by ``POST /community-help/escalations/run`` (manual,
    barn-scoped) and core/lifespan.py's ``_community_help_escalation_loop``
    (automatic, gated by ``DISABLE_COMMUNITY_HELP_ESCALATION``), so neither
    can drift from the other. Idempotent: an alert escalates once."""
    current = now or now_utc()
    cutoff = iso(current - timedelta(hours=hours))
    query: Dict[str, Any] = {"status": ALERT_OPEN, "escalated_at": None, "created_at": {"$lte": cutoff}}
    if barn_id:
        query["barn_id"] = barn_id
    rows = await db[ALERTS_COLLECTION].find(query, {"_id": 0}).to_list(10_000)
    stats = {"scanned": len(rows), "escalated": 0}
    escalated: List[Dict[str, Any]] = []
    for alert in rows:
        if alert.get("escalated_at"):
            continue
        admins = await barn_staff_ids(db, alert["barn_id"], ESCALATION_ROLES)
        ts = iso(current)
        recipients = sorted(set(alert.get("recipient_user_ids") or []) | set(admins))
        # Fenced on "not yet escalated": a manual run and the loop racing
        # each other escalate (and notify) once.
        changed = await db[ALERTS_COLLECTION].update_one(
            {"id": alert["id"], "escalated_at": None},
            {"$set": {"escalated_at": ts, "escalation_recipient_user_ids": admins,
                      "recipient_user_ids": recipients, "updated_at": ts}},
        )
        if not getattr(changed, "modified_count", 1):
            continue
        await notify_users(
            db, admins, event_type="community_help.alert_escalated",
            title=f"Escalated: {alert.get('kind', 'issue').replace('_', ' ')} on {alert.get('horse_name') or 'a horse'}",
            summary=(f"Community alert unacknowledged for {hours}h: {alert.get('message', '')[:140]}"),
            resource_id=alert["id"], horse_ids=[alert.get("horse_id")], now=current, barn_id=alert.get("barn_id"),
        )
        await audit.record(
            action="community_help.alert.escalated", barn_id=alert["barn_id"],
            actor_role="system", resource_type="community_help_alert", resource_id=alert["id"],
            metadata={"hours": hours, "route": alert.get("route"), "escalated_to": admins},
        )
        stats["escalated"] += 1
        escalated.append({"alert_id": alert["id"], "barn_id": alert["barn_id"], "escalated_to": admins})
    return {"stats": stats, "escalated": escalated, "automation_enabled": escalation_automation_enabled()}


# --- a member's report when staff complete the task first (FD-2026-10-09-52) ---

COMMUNITY_COMPLETION_PREFIX = "community-help:"


async def supersede_pending_reports(db, *, task: Dict[str, Any], completion: Dict[str, Any],
                                    actor: Dict[str, Any], now: Optional[datetime] = None) -> List[str]:
    """Staff recorded the task done while a member's report was waiting.

    F-35-10 (founder decision FD-2026-10-09-52, option A): the staff
    completion stands, the member's report closes as `superseded_by_staff`
    with no credit and no reviewer action, and the member is told. The
    approval path completes through the engine too, under a
    `community-help:` completion id; that call is the report being approved,
    never one to supersede. Returns the ids of the reports closed."""
    if str(completion.get("client_completion_id") or "").startswith(COMMUNITY_COMPLETION_PREFIX):
        return []
    if task.get("category") in {"turnout_out", "turnout_in"}:
        from core.turnout_recording import reconcile_reports
        return await reconcile_reports(db, task, completion, actor, now)
    barn_id = task.get("barn_id")
    pending = await db[REPORTS_COLLECTION].find(
        {"barn_id": barn_id, "task_id": task.get("id"), "status": REPORT_PENDING}, {"_id": 0},
    ).to_list(50)
    if not pending:
        return []
    ts = iso(now or now_utc())
    closed: List[str] = []
    # Say what staff actually recorded: done, skipped or cancelled.
    recorded = {"skipped": "marked this skipped", "cancelled": "cancelled this task"}.get(
        str(task.get("status") or ""), "recorded this as done")
    for report in pending:
        update = {"status": REPORT_SUPERSEDED, "superseded_at": ts,
                  "superseded_by_user_id": actor.get("id"), "superseded_by_name": _name(actor),
                  "completion_id": completion.get("id"), "updated_at": ts}
        # Fenced on "still pending": an approval that got there first stands.
        changed = await db[REPORTS_COLLECTION].update_one(
            {"id": report["id"], "barn_id": barn_id, "status": REPORT_PENDING}, {"$set": update})
        if not getattr(changed, "modified_count", 1):
            continue
        await notify_users(
            db, [report.get("reported_by_user_id")], event_type="community_help.report_superseded",
            title=f"Recorded by staff: {report.get('task_title')}",
            summary=f"{_name(actor)} {recorded} before your report was reviewed; your report is closed",
            resource_id=report["id"], task_id=task.get("id"), horse_ids=report.get("linked_horse_ids"), now=now, barn_id=barn_id,
        )
        await audit.record(
            action="community_help.report.superseded", user=actor, barn_id=barn_id,
            resource_type="community_help_report", resource_id=report["id"],
            metadata={"task_id": task.get("id"), "completion_id": completion.get("id"),
                      "reported_by_user_id": report.get("reported_by_user_id"), "outcome": report.get("outcome")},
        )
        closed.append(report["id"])
    if closed:  # an approval that won the race keeps the task's review flag
        await db.tasks.update_one(
            {"id": task.get("id"), "barn_id": barn_id},
            {"$set": {"updated_at": ts}, "$unset": {"community_review_state": "", "community_report_id": ""}},
        )
    return closed


async def reconcile_stale_pending_reports(db, barn_id: str, now: Optional[datetime] = None) -> List[str]:
    """Apply the same rule to reports left pending from before it existed, or
    by a completion the hook missed: a pending report on a task that staff
    have already completed closes as superseded when the queue or board is
    next read. A completion under the `community-help:` id is an approval in
    flight and is left alone."""
    pending = await db[REPORTS_COLLECTION].find(
        {"barn_id": barn_id, "status": REPORT_PENDING}, {"_id": 0},
    ).to_list(None)  # every pending report, not the first 200
    if not pending:
        return []
    closed: List[str] = []
    for report in pending:
        task = await db.tasks.find_one({"id": report.get("task_id"), "barn_id": barn_id}, {"_id": 0})
        if not task or task.get("status") not in TERMINAL_TASK_STATUSES:
            continue
        from core import care_task_outcomes  # a partial progress record never closed the task
        completion = await db.task_completions.find_one(
            {"task_id": task["id"], "voided": {"$ne": True}, **care_task_outcomes.canonical_filter()}, {"_id": 0},
        )
        if not completion or str(completion.get("client_completion_id") or "").startswith(COMMUNITY_COMPLETION_PREFIX):
            continue
        actor = await db.users.find_one({"id": completion.get("completed_by_user_id")}, {"_id": 0}) or {
            "id": completion.get("completed_by_user_id"), "full_name": "Barn staff", "role": "staff"}
        closed += await supersede_pending_reports(db, task=task, completion=completion, actor=actor, now=now)
    return closed


async def claim_report_slot(db, *, barn_id: str, task_id: str, report_id: str,
                            now: Optional[datetime] = None) -> Optional[str]:
    """FF-23-R003: one report at a time waits for review on a task.

    Returns None when this report holds the task's review slot, else the id
    of the report that does (or "in_progress" while another submission is
    still being written). A slot naming a report that is no longer pending,
    or one left by a failed submission, is taken over by compare-and-set.
    """
    from pymongo.errors import DuplicateKeyError
    current = now or now_utc()
    key = f"{barn_id}:{task_id}"
    for _ in range(3):
        slot = await db[SLOTS_COLLECTION].find_one({"_id": key})
        if slot is None:
            try:
                await db[SLOTS_COLLECTION].insert_one({"_id": key, "report_id": report_id, "at": iso(current)})
                return None
            except DuplicateKeyError:
                continue
        holder = slot.get("report_id")
        if holder:
            held = await db[REPORTS_COLLECTION].find_one({"id": holder, "barn_id": barn_id}, {"_id": 0, "status": 1})
            if held and held.get("status") == REPORT_PENDING:
                return holder
            if held is None:
                try:
                    stamped = datetime.fromisoformat(str(slot.get("at")).replace("Z", "+00:00"))
                except ValueError:
                    stamped = None
                if stamped and current - stamped < SLOT_WRITE_GRACE:
                    return "in_progress"
        taken = await db[SLOTS_COLLECTION].update_one({"_id": key, "report_id": holder},
                                                      {"$set": {"report_id": report_id, "at": iso(current)}})
        if getattr(taken, "modified_count", 0) == 1:
            return None
    return "in_progress"
