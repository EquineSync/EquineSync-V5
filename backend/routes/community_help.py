"""routes/community_help.py — community help routes (founder decisions, 4–5 Sep and 8 Sep 2026).

Surfaces, all barn-scoped and all on top of core/community_help.py:

  * settings: the facility-wide switch (barn admin/manager), each trainer's
    roster switch (the trainer only), and the member's own opt-in;
  * the member board: routine-husbandry tasks the member may report on;
  * reports: a member's "I did this" lands as pending community review and
    is approved or rejected by a trainer / barn manager / barn admin —
    approval is what writes the official completion, as the reviewer;
  * alerts: a member's observed injury / issue / work-order item, sent to
    the assigned trainer or the barn admin/manager, acknowledged by staff,
    escalated after 24 hours unacknowledged;
  * the review queue and a manual escalation pass.

Nothing here writes a medication, health, or incident record; see
core/community_help.py's WRITE_COLLECTIONS and the tests that pin it.
"""
from __future__ import annotations

from core import care_editor_commands

from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Body, Depends, HTTPException, Request
from pydantic import BaseModel, Field, field_validator

from core import audit
from core import community_help as ch
from core import community_help_programs as programs
from core import community_help_v2 as v2
from core.horse_scope import NOT_MERGED
from core.permissions import require, require_capability
from core.tenancy import resolve_barn_id
from task_engine import CompleteBody, TaskEngine


class ProgramToggleIn(BaseModel):
    enabled: bool


class MembershipIn(BaseModel):
    opted_in: bool


class ReportIn(BaseModel):
    client_report_id: str = Field(..., min_length=6, max_length=128)
    outcome: str = "done"
    notes: Optional[str] = Field(default=None, max_length=2000)
    payload_actual: Dict[str, Any] = Field(default_factory=dict)
    # FF-23-R004 (community_help_v2): when the work was actually done.
    performed_at: Optional[str] = None

    @field_validator("outcome")
    @classmethod
    def _outcome(cls, value: str) -> str:
        value = (value or "").strip().lower()
        if value not in ch.REPORT_OUTCOMES:
            raise ValueError("outcome must be done or partial")
        return value


class ReviewIn(BaseModel):
    note: Optional[str] = Field(default=None, max_length=2000)


class AlertIn(BaseModel):
    horse_id: str
    kind: str
    message: str = Field(..., min_length=3, max_length=2000)
    location_id: Optional[str] = None

    @field_validator("kind")
    @classmethod
    def _kind(cls, value: str) -> str:
        value = (value or "").strip().lower()
        if value not in ch.ALERT_KINDS:
            raise ValueError("kind must be injury, issue, or work_order")
        return value


def _deny(user: Dict[str, Any], what: str, message: str, request: Optional[Request] = None,
          status: int = 403, **meta: Any):
    """403/409 with an audit denial entry, so a refused community action is
    as visible in the trail as an accepted one."""
    try:
        import asyncio
        loop = asyncio.get_running_loop()
        task = loop.create_task(audit.record(
            action="community_help.denied", user=user, request=request, outcome="denied",
            status_code=status, resource_type="community_help", resource_id=what,
            metadata={"what": what, "message": message, **meta},
        ))
        audit._bg_tasks.add(task)
        task.add_done_callback(audit._bg_tasks.discard)
    except Exception:  # pragma: no cover - audit must never break the denial
        pass
    raise HTTPException(status, message)


def _safe_report(row: Dict[str, Any]) -> Dict[str, Any]:
    keys = ("id", "barn_id", "task_id", "task_title", "task_category", "linked_horse_ids",
            "reported_by_user_id", "reported_by_name", "reported_by_role", "reported_at", "outcome",
            "notes", "payload_actual", "status", "reviewed_at", "reviewed_by_user_id", "review_note",
            "completion_id", "created_at", "updated_at",
            # G1 WS-E (HLF-118): who stepped aside, and the appeal if there was one
            "reviewed_by_name", "recused_reviewer_ids", "recusals", "appeal",
            # FD-2026-10-09-52: staff recorded the task done first
            "superseded_at", "superseded_by_name",
            # FF-23 (community_help_v2): when the work was done; the member left the program
            "performed_at", "member_withdrawn_at",
            # FF-23-R006 (help_completion_gate): accepted as a factual report, not a completion
            "accepted_as", "accepted_as_reason")
    return {k: row.get(k) for k in keys}


def _safe_alert(row: Dict[str, Any]) -> Dict[str, Any]:
    keys = ("id", "barn_id", "horse_id", "horse_name", "kind", "message", "location_id",
            "reported_by_user_id", "reported_by_name", "reported_by_role", "status", "route",
            "recipient_user_ids", "created_at", "acknowledged_at", "acknowledged_by_user_id",
            "acknowledged_by_name", "escalated_at", "escalation_recipient_user_ids", "updated_at")
    return {k: row.get(k) for k in keys}


def build_router(*, db, get_current_user, analytics_track=None) -> APIRouter:
    router = APIRouter(prefix="/community-help", tags=["community-help"])
    engine = TaskEngine(db, analytics_track)

    async def _member_scope(user: Dict[str, Any]) -> Dict[str, Any]:
        return await ch.resolve_member_scope(db, resolve_barn_id(user), user)

    async def _require_active_member(user: Dict[str, Any], request: Request, what: str, covers, *,
                                     admitted_only: bool = True) -> Dict[str, Any]:
        """The scope this member may raise something in. covers(scope) says whether a scope reaches the task or horse asked
        about; a scope that doesn't is returned, for the route's own "not found"."""
        if not ch.is_member_role(user):
            _deny(user, what, "Community help is for rider, owner, and guardian accounts", request)
        # B31 (founder, 27 Oct): an alert needs only opting in, admitted to a program or not.
        resolve = ch.resolve_member_scope if admitted_only else ch.resolve_alert_scope
        scope = await resolve(db, resolve_barn_id(user), user, writing=True)
        if not covers(scope) and covers(await resolve(db, resolve_barn_id(user), user)):
            # Founder C103: they read this one and don't raise it themselves, so the program being off is not the reason.
            # The editor command gives the same answer first too (care_editor_commands.validate_registered).
            _deny(user, what, care_editor_commands.NOT_YOURS_TO_RAISE, request, mode=scope["mode"])
        if scope.get("mode") == "not_admitted":
            _deny(user, what, "This community help program admits members by invitation or request; you are not admitted yet", request)
        if scope["mode"] == "off":
            _deny(user, what, "Community help is not enabled for you at this facility", request,
                  mode=scope["mode"])
        if scope["mode"] == "not_opted_in":
            _deny(user, what, "Opt in to community help before reporting", request, mode=scope["mode"])
        return scope

    def _require_reviewer(user: Dict[str, Any], request: Request, what: str) -> None:
        if not ch.is_reviewer_role(user):
            _deny(user, what, "Trainer or Barn Manager access required", request)

    async def _require_covers(user: Dict[str, Any], request: Request, what: str, report: Dict[str, Any]) -> None:
        # FF-23-R001 (community_help_v2): a trainer decides on their own roster's horses.
        # The editor command runs the same check before its receipt is claimed.
        if v2.enabled() and not await v2.trainer_covers(db, resolve_barn_id(user), user, report.get("linked_horse_ids")):
            _deny(user, what, "This report is about horses outside your roster", request, report_id=report.get("id"))

    @router.get("/capabilities")
    async def capabilities(user=Depends(get_current_user)):
        return v2.capabilities(ch.is_member_role(user), ch.is_reviewer_role(user))

    # -- settings ------------------------------------------------------------

    @router.get("/settings")
    async def get_settings(user=Depends(get_current_user)):
        barn_id = resolve_barn_id(user)
        facility = await ch.facility_settings(db, barn_id)
        programs = await db[ch.SETTINGS_COLLECTION].find(
            {"barn_id": barn_id, "scope": "trainer"}, {"_id": 0},
        ).to_list(500)
        trainer_ids = [p.get("trainer_user_id") for p in programs if p.get("trainer_user_id")]
        names: Dict[str, str] = {}
        if trainer_ids:
            trainers = await db.users.find(
                {"id": {"$in": trainer_ids}}, {"_id": 0, "id": 1, "full_name": 1, "email": 1},
            ).to_list(500)
            for t in trainers:
                names[t["id"]] = t.get("full_name") or t.get("email") or "Trainer"
        my_program = None
        if ch._role(user) == "trainer":
            row = await ch.trainer_settings(db, barn_id, user["id"])
            my_program = {"enabled": bool(row.get("enabled")), "updated_at": row.get("updated_at")}
        scope = await _member_scope(user)
        membership = await ch.membership_for(db, barn_id, user)
        return {
            "facility": {"enabled": bool(facility.get("enabled")), "updated_at": facility.get("updated_at"),
                         "updated_by_user_id": facility.get("updated_by_user_id")},
            "trainer_programs": [
                {"trainer_user_id": p.get("trainer_user_id"),
                 "trainer_name": names.get(p.get("trainer_user_id"), p.get("trainer_name") or "Trainer"),
                 "enabled": bool(p.get("enabled")), "updated_at": p.get("updated_at")}
                for p in programs
            ],
            "my_trainer_program": my_program,
            "membership": {"eligible": ch.is_member_role(user), "opted_in": bool(membership.get("opted_in")),
                           "opted_in_at": membership.get("opted_in_at")},
            "scope": {"mode": scope["mode"], "covered_by": scope.get("covered_by"),
                      "horse_ids": scope.get("horse_ids"), "trainer_user_ids": scope.get("trainer_user_ids")},
            "policy": {
                "routine_task_categories": sorted(ch.ROUTINE_TASK_CATEGORIES),
                "routine_custom_types": sorted(ch.ROUTINE_CUSTOM_TYPES),
                "excluded_task_categories": sorted(ch.EXCLUDED_TASK_CATEGORIES),
                "alert_kinds": sorted(ch.ALERT_KINDS),
                "escalation_hours": ch.ESCALATION_HOURS,
                "escalation_automation_enabled": ch.escalation_automation_enabled(),
                "creates_health_or_incident_records": False,
            },
            "can_manage_facility": ch._role(user) in ch.ESCALATION_ROLES,
            "can_review": ch.is_reviewer_role(user),
        }

    @router.put("/settings/facility",
                dependencies=[Depends(require_capability("barn:manage", get_current_user))])
    async def set_facility(body: ProgramToggleIn, request: Request, user=Depends(get_current_user)):
        require(user, "barn:manage")
        doc = await ch.set_program_enabled(
            db, barn_id=resolve_barn_id(user), scope="facility", enabled=body.enabled, actor=user, request=request,
        )
        return {"facility": {"enabled": bool(doc.get("enabled")), "updated_at": doc.get("updated_at")}}

    @router.put("/settings/trainer")
    async def set_trainer(body: ProgramToggleIn, request: Request, user=Depends(get_current_user)):
        if ch._role(user) != "trainer":
            _deny(user, "settings.trainer", "Only a trainer can enable community help for their roster", request)
        doc = await ch.set_program_enabled(
            db, barn_id=resolve_barn_id(user), scope="trainer", enabled=body.enabled, actor=user,
            trainer_user_id=user["id"], request=request,
        )
        return {"my_trainer_program": {"enabled": bool(doc.get("enabled")), "updated_at": doc.get("updated_at")}}

    @router.put("/membership")
    async def set_membership(body: MembershipIn, request: Request, user=Depends(get_current_user)):
        if not ch.is_member_role(user):
            _deny(user, "membership", "Community help is for rider, owner, and guardian accounts", request)
        doc = await ch.set_membership(db, barn_id=resolve_barn_id(user), user=user, opted_in=body.opted_in,
                                      request=request)
        if v2.enabled():
            # FF-23-R002: a member who leaves has their waiting reports flagged
            # for the reviewer; rejoining clears the flag.
            await v2.flag_withdrawn_reports(db, resolve_barn_id(user), user, doc.get("updated_at"), opted_in=body.opted_in)
        scope = await _member_scope(user)
        return {"membership": {"opted_in": bool(doc.get("opted_in")), "opted_in_at": doc.get("opted_in_at")},
                "scope": {"mode": scope["mode"], "horse_ids": scope.get("horse_ids")}}

    # -- programs: join modes and qualifications (FF-23-R001, QR-080) -----------

    def _programs_on() -> None:
        if not programs.enabled():
            raise HTTPException(404, "Not found")

    async def _program_keys(barn_id: str) -> List[Dict[str, Any]]:
        rows = await db[ch.SETTINGS_COLLECTION].find({"barn_id": barn_id, "scope": "trainer"}, {"_id": 0, "trainer_user_id": 1}).to_list(500)
        return [programs.program_key("facility", None)] + [programs.program_key("trainer", r["trainer_user_id"]) for r in rows if r.get("trainer_user_id")]

    @router.get("/programs")
    async def list_programs(user=Depends(get_current_user)):
        _programs_on()
        barn_id = resolve_barn_id(user)
        facility_on = bool((await ch.facility_settings(db, barn_id)).get("enabled"))
        settings_rows = await db[ch.SETTINGS_COLLECTION].find({"barn_id": barn_id, "scope": "trainer"}, {"_id": 0}).to_list(500)
        trainer_names = {r.get("trainer_user_id"): r.get("trainer_name") for r in settings_rows}
        out = []
        today = await programs.barn_today(db, barn_id)
        for key in await _program_keys(barn_id):
            rules = await programs.rules_for(db, barn_id, key)
            row = {**key, "join_mode": rules["join_mode"], "qualifications": rules["qualifications"],
                   "starter_list": bool(rules.get("starter_list")), "labels": programs.program_labels(rules),
                   "task_requirements": rules["task_requirements"], "version": rules.get("version", 0),
                   "can_operate": programs.may_operate(user, key),
                   "name": "Facility program" if key["scope"] == "facility" else f"{trainer_names.get(key['trainer_user_id']) or 'Trainer'}'s program",
                   # While the facility-wide program is on, it governs; trainer programs wait.
                   "governs": key["scope"] == "facility" or not facility_on}
            if row["can_operate"]:
                row["admissions"] = [{**a, "eligible_labels": programs.held_labels(a, today, rules)} for a in await db[programs.ADMISSIONS].find(
                    {"barn_id": barn_id, **key}, {"_id": 0, "history": 0}).to_list(500)]
            elif ch.is_member_role(user) and await _covers(barn_id, user, key):
                mine = await programs.admission_for(db, barn_id, key, user["id"])
                row["my_admission"] = {**{k: (mine or {}).get(k) for k in ("state", "qualification_records",
                                                                            "qualifications_version")},
                                       "eligible_labels": programs.held_labels(mine, today, rules)}
            else:
                continue
            out.append(row)
        members = []
        if any(row["can_operate"] for row in out):
            # Who an operator can invite or admit: the barn's rider, owner and guardian accounts.
            from core import barn_members  # call time: harnesses stub core modules
            here = await barn_members.members(db, barn_id, ch.MEMBER_ROLES)
            admitted = [a for row in out for a in row.get("admissions", [])]
            rows = await db.users.find({"id": {"$in": sorted({*here, *(a["user_id"] for a in admitted)})}},
                                       {"_id": 0, "id": 1, "full_name": 1}).to_list(None)
            names = {r["id"]: r.get("full_name") or "Member" for r in rows}
            members = [{"id": r["id"], "name": names[r["id"]], "role": here[r["id"]]} for r in rows if r["id"] in here]
            for a in admitted:  # someone no longer a member keeps their name here, so the operator sees who they remove
                a["name"] = names.get(a["user_id"], "Member")
        return {"programs": out, "members": members, "join_modes": list(programs.JOIN_MODES),
                "starter_labels": list(programs.STARTER_LABELS), "unavailable": dict(programs.UNAVAILABLE)}

    @router.put("/programs/rules")
    async def put_program_rules(request: Request, body: Dict[str, Any] = Body(...), user=Depends(get_current_user)):
        _programs_on()
        key = programs.program_key(body.get("scope"), body.get("trainer_user_id"))
        doc = await programs.set_rules(db, user, resolve_barn_id(user), key, body)
        await audit.record(action="community_help.program.rules_changed", user=user, request=request, barn_id=resolve_barn_id(user),
                           resource_type="community_help_program", resource_id=f"{key['scope']}:{key['trainer_user_id'] or ''}",
                           metadata={"join_mode": doc["join_mode"], "qualifications": len(doc["qualifications"])})
        return doc

    async def _barn_member(barn_id: str, user_id: Any) -> Optional[Dict[str, Any]]:
        """A current rider, owner or guardian account of this barn: home barn, or
        an active facility membership here (core/barn_members.py)."""
        if not isinstance(user_id, str) or len(user_id) > 100:
            return None
        from core import barn_members  # call time: harnesses stub core modules
        role = (await barn_members.members(db, barn_id, ch.MEMBER_ROLES, only=[user_id])).get(user_id)
        return {"id": user_id, "role": role, "barn_id": barn_id} if role else None

    async def _covers(barn_id: str, member: Dict[str, Any], key: Dict[str, Any]) -> bool:
        base = await ch._program_scope(db, barn_id, member)
        if key["scope"] == "facility":
            return base.get("covered_by") == "facility"
        return base.get("covered_by") == "trainer" and key["trainer_user_id"] in (base.get("trainer_user_ids") or [])

    @router.post("/programs/admissions")
    async def program_admission(request: Request, body: Dict[str, Any] = Body(...), user=Depends(get_current_user)):
        """Operator: invite, approve a request, decline, remove, or set a member's
        qualifications. Member: ask to join, accept an invitation, withdraw."""
        _programs_on()
        barn_id = resolve_barn_id(user)
        key = programs.program_key(body.get("scope"), body.get("trainer_user_id"))
        action = body.get("action")
        rules = await programs.rules_for(db, barn_id, key)
        open_mode = rules["join_mode"] == "open"
        target = body.get("user_id") if isinstance(body.get("user_id"), str) else None
        current = await programs.admission_for(db, barn_id, key, target) if target else None
        state = (current or {}).get("state")
        closed = (None, "declined", "revoked", "withdrawn")
        qualifications = None
        if action in programs.QUALIFICATION_ACTIONS:
            # FF-22-R007 (founder, 27 Oct): members claim, the program's operator confirms.
            taking_part = state == "approved" or (open_mode and state is None)

            async def in_open_program(member: Dict[str, Any]) -> bool:
                # With no admission row yet, an open program's member must be covered by it and
                # opted in, or a row recorded here would admit them later unasked.
                scope = await ch._program_scope(db, barn_id, member)
                return bool(scope.get("opted_in")) and await _covers(barn_id, member, key)
            if action in ("claim_qualification", "withdraw_claim"):
                if target != user["id"] or not ch.is_member_role(user):
                    _deny(user, "program.qualification", "Only the member can do that", request)
                if not taking_part or (state is None and not await in_open_program(user)) or (
                        state is not None and not await _covers(barn_id, user, key)):
                    raise HTTPException(409, "Claim a qualification in a program you take part in.")
            else:
                if not programs.may_operate(user, key):
                    _deny(user, "program.qualification", "Only the program's operator can do that", request)
                member = await _barn_member(barn_id, target)
                if not member:
                    raise HTTPException(422, "Choose a rider, owner or guardian of this barn.")
                if not taking_part or (state is None and not await in_open_program(member)):
                    raise HTTPException(409, "Give qualifications to a member who is taking part.")
            await programs.ensure_admission_index(db)
            doc = await programs.update_qualification(db, user, barn_id, key, rules, target, action, body)
            await audit.record(action=f"community_help.program.{action}", user=user, request=request, barn_id=barn_id,
                               resource_type="community_help_admission", resource_id=doc["id"],
                               metadata={"scope": key["scope"], "member_user_id": target, "label": body.get("label")})
            return {**{k: v for k, v in doc.items() if k != "history"},
                    "eligible_labels": programs.held_labels(doc, await programs.barn_today(db, barn_id), rules)}
        if action in ("request", "accept", "withdraw"):
            if target != user["id"] or not ch.is_member_role(user):
                _deny(user, "program.admission", "Only the member can do that", request)
            if action == "request":
                if rules["join_mode"] != "request" or state not in closed or not await _covers(barn_id, user, key):
                    raise HTTPException(409, "This program does not take a join request from you now.")
            if action == "accept" and state != "invited":
                raise HTTPException(409, "There is no invitation to accept.")
            if action == "withdraw" and not (state in ("approved", "requested", "invited") or (open_mode and state is None)):
                raise HTTPException(409, "You are not taking part in this program.")
            new_state = {"request": "requested", "accept": "approved", "withdraw": "withdrawn"}[action]
        elif action in ("invite", "approve", "decline", "revoke"):
            if not programs.may_operate(user, key):
                _deny(user, "program.admission", "Only the program's operator can do that", request)
            # Someone with an admission here can still be taken out once they are no longer a current member; without
            # one, even in an open program, the target must be a current member (an id from another barn has no row).
            if not (state is not None and action in ("decline", "revoke")) and not await _barn_member(barn_id, target):
                raise HTTPException(422, "Choose a rider, owner or guardian of this barn.")
            if action == "invite" and (rules["join_mode"] != "invitation" or state not in closed):
                raise HTTPException(409, "This member cannot be invited now.")
            if action == "approve" and state != "requested":
                # Admission follows the member's own request; an invitation needs their acceptance.
                raise HTTPException(409, "Only a member's request can be approved.")
            if action == "decline" and state != "requested":
                raise HTTPException(409, "There is no request to decline.")
            if action == "revoke" and not (state == "approved" or (open_mode and state is None)):
                raise HTTPException(409, "This member is not taking part.")
            # Qualifications are recorded one label at a time (claim, confirm), never in bulk here.
            new_state = {"invite": "invited", "approve": "approved", "decline": "declined", "revoke": "revoked"}[action]
        else:
            raise HTTPException(422, "Unknown action.")
        await programs.ensure_admission_index(db)
        doc = await programs.record_admission(db, user, barn_id, key, target, new_state, qualifications, body.get("note"),
                                              expected=state)
        if v2.enabled():
            member = await _barn_member(barn_id, target) or {"id": target}
            if new_state in ("withdrawn", "revoked") and not ch.scope_is_active(await ch.resolve_member_scope(db, barn_id, member)):
                # Only when no program still covers the member are their waiting reports flagged.
                await v2.flag_withdrawn_reports(db, barn_id, {"id": target}, doc["updated_at"])
            if new_state == "approved":
                await v2.flag_withdrawn_reports(db, barn_id, {"id": target}, doc["updated_at"], opted_in=True)
        await audit.record(action=f"community_help.program.{action}", user=user, request=request, barn_id=barn_id,
                           resource_type="community_help_admission", resource_id=doc["id"],
                           metadata={"scope": key["scope"], "member_user_id": target, "state": new_state})
        return {k: v for k, v in doc.items() if k != "history"}

    # -- member board ---------------------------------------------------------

    @router.get("/board")
    async def board(user=Depends(get_current_user)):
        barn_id = resolve_barn_id(user)
        scope = await _member_scope(user)
        await ch.reconcile_stale_pending_reports(db, barn_id)
        tasks = await ch.board_tasks(db, barn_id, scope)
        if programs.enabled():
            # FF-22-R007 / QR-080: tasks needing a qualification the member lacks are not offered.
            tasks = [t for t in tasks if programs.task_allowed(scope, t)]
        # Founder C103: a minor owner reads a task on their own horse without being the one to report it.
        report_scope = await ch.resolve_member_scope(db, barn_id, user, writing=True)
        report_task_ids = [t["id"] for t in tasks if ch.task_in_scope(report_scope, t)
                           and (not programs.enabled() or programs.task_allowed(report_scope, t))]
        if v2.enabled():
            tasks = [v2.trim_board_task(t, scope) for t in tasks]
        horse_ids = sorted({h for t in tasks for h in t.get("linked_horse_ids") or []})
        horses = []
        if horse_ids:
            horses = await db.horses.find({"barn_id": barn_id, "id": {"$in": horse_ids}},
                                          {"_id": 0, "id": 1, "name": 1}).to_list(500)
        scope_horses = []
        # B31 (founder, 27 Oct): alerts need only opting in, so they are offered from the scope
        # before admission narrows it; tasks above still need admission.
        alert_scope = await ch.resolve_alert_scope(db, barn_id, user, writing=True)
        if ch.scope_is_active(alert_scope):
            q: Dict[str, Any] = {"barn_id": barn_id, **NOT_MERGED}
            if alert_scope.get("horse_ids") is not None:
                q["id"] = {"$in": list(alert_scope["horse_ids"])}
            elif alert_scope.get("fenced_horse_ids"):
                q["id"] = {"$nin": alert_scope["fenced_horse_ids"]}
            scope_horses = await db.horses.find(q, {"_id": 0, "id": 1, "name": 1}).sort("name", 1).to_list(500)
        my_reports = await db[ch.REPORTS_COLLECTION].find(
            {"barn_id": barn_id, "reported_by_user_id": user["id"]}, {"_id": 0},
        ).sort("created_at", -1).to_list(50)
        # A task says that a report waits on it, not whose; the list above stops at the newest.
        my_pending = await db[ch.REPORTS_COLLECTION].find(
            {"barn_id": barn_id, "reported_by_user_id": user["id"], "status": ch.REPORT_PENDING}, {"_id": 0, "task_id": 1},
        ).to_list(500)
        my_alerts = await db[ch.ALERTS_COLLECTION].find(
            {"barn_id": barn_id, "reported_by_user_id": user["id"]}, {"_id": 0},
        ).sort("created_at", -1).to_list(50)
        return {
            "scope": {"mode": scope["mode"], "covered_by": scope.get("covered_by"),
                      "horse_ids": scope.get("horse_ids"), "opted_in": scope.get("opted_in")},
            "tasks": tasks,
            "report_task_ids": report_task_ids,
            "horses": {h["id"]: h.get("name") for h in horses},
            "alertable_horses": [{"id": h["id"], "name": h.get("name")} for h in scope_horses],
            "can_alert": ch.scope_is_active(alert_scope),
            "my_reports": [_safe_report(r) for r in my_reports[:20]],
            "my_pending_task_ids": sorted({r["task_id"] for r in my_pending if r.get("task_id")}),
            "my_alerts": [_safe_alert(a) for a in my_alerts[:20]],
        }

    # -- reports ---------------------------------------------------------------

    @router.post("/tasks/{task_id}/report")
    async def report_task(task_id: str, body: ReportIn, request: Request, user=Depends(get_current_user)):
        barn_id = resolve_barn_id(user)
        task = await db.tasks.find_one({"id": task_id, "barn_id": barn_id}, {"_id": 0})
        scope = await _require_active_member(user, request, "report", lambda s: bool(task) and ch.task_in_scope(s, task))
        if not task or not ch.task_in_scope(scope, task):
            raise HTTPException(404, "Task not found")
        if programs.enabled() and not programs.task_allowed(scope, task):
            _deny(user, "report", "This task needs a qualification your program has not given you", request, task_id=task_id)
        if not ch.is_community_help_eligible(task):
            _deny(user, "report", "This task is not routine husbandry and cannot be reported through community help",
                  request, task_id=task_id, category=task.get("category"))
        performed = None
        if v2.enabled():
            # FF-23-R004: when the work was done, and flat recorded values only.
            checked = await v2.check_report_input(db, barn_id, user, task, body.model_dump())
            performed = checked["performed_at"]
            body = body.model_copy(update={"payload_actual": checked["payload_actual"]})
        if task.get("category") in {"turnout_out", "turnout_in"}:
            from core.turnout_recording import submit_member_report
            result = await submit_member_report(db, task, body, user, scope, request, performed_at=performed)
            return {"report": _safe_report(result["report"]), "deduped": result["deduped"]}
        if task.get("status") in ch.TERMINAL_TASK_STATUSES:
            raise HTTPException(409, "This task is already closed")
        existing = await db[ch.REPORTS_COLLECTION].find_one(
            {"barn_id": barn_id, "task_id": task_id, "client_report_id": body.client_report_id}, {"_id": 0},
        )
        if existing:
            return {"report": _safe_report(existing), "deduped": True}
        pending = await db[ch.REPORTS_COLLECTION].find_one(
            {"barn_id": barn_id, "task_id": task_id, "status": ch.REPORT_PENDING}, {"_id": 0},
        )
        if pending:
            raise HTTPException(409, {"code": "community_review_pending", "report_id": pending["id"],
                                      "message": "A report on this task is already waiting for staff review"})
        doc = ch.build_report_doc(task=task, member=user, client_report_id=body.client_report_id,
                                  outcome=body.outcome, notes=body.notes, payload_actual=body.payload_actual)
        if performed:
            doc["performed_at"] = performed
        holder = await ch.claim_report_slot(db, barn_id=barn_id, task_id=task_id, report_id=doc["id"])
        if holder:
            # Two members reporting at once: the first holds the slot.
            raise HTTPException(409, {"code": "community_review_pending", "report_id": None if holder == "in_progress" else holder,
                                      "message": "A report on this task is already waiting for staff review"})
        await db[ch.REPORTS_COLLECTION].insert_one(doc)
        await db.tasks.update_one(
            {"id": task_id, "barn_id": barn_id},
            {"$set": {"community_review_state": "pending", "community_report_id": doc["id"],
                      "updated_at": doc["created_at"]}},
        )
        reviewers = await ch.report_reviewer_ids(db, barn_id, task)
        await ch.notify_users(
            db, reviewers, event_type="community_help.report_submitted",
            title=f"Community report: {task.get('title')}",
            summary=f"{doc['reported_by_name']} reported {body.outcome}; waiting for your review",
            barn_id=barn_id, resource_id=doc["id"], task_id=task_id, horse_ids=doc["linked_horse_ids"],
        )
        await audit.record(
            action="community_help.report.submitted", user=user, request=request, barn_id=barn_id,
            resource_type="community_help_report", resource_id=doc["id"],
            metadata={"task_id": task_id, "category": task.get("category"), "outcome": body.outcome,
                      "reviewers_notified": len(reviewers)},
        )
        return {"report": _safe_report(doc), "deduped": False}

    # -- alerts ------------------------------------------------------------------

    @router.post("/alerts")
    async def create_alert(body: AlertIn, request: Request, user=Depends(get_current_user)):
        """Raising an alert is the emergency path. A required qualification hides a task but never
        blocks an emergency or immediate-judgment action (QR-095; founder, 27 Oct, final), so no
        program qualification is checked here; and any opted-in member may raise one, admitted to
        a program or not (B31). It goes where alerts always went, and also to the operator of the
        program it came from (B32)."""
        barn_id = resolve_barn_id(user)
        horse = await db.horses.find_one({"id": body.horse_id, "barn_id": barn_id}, {"_id": 0})
        scope = await _require_active_member(user, request, "alert", lambda s: bool(horse) and ch.horse_in_scope(s, body.horse_id),
                                             admitted_only=False)
        if not horse or not ch.horse_in_scope(scope, body.horse_id):
            raise HTTPException(404, "Horse not found")
        recipients, route = await ch.alert_recipients(db, barn_id, horse)
        operators: List[str] = []
        if programs.enabled():
            # B32: the operator is told, for information; acknowledging and the 24 h escalation stay
            # with the built recipients.
            operators = [uid for uid in await programs.alert_operators(db, barn_id, scope, body.horse_id)
                         if uid != user["id"] and uid not in recipients]
        ts = ch.iso(ch.now_utc())
        doc = {
            "id": ch.new_id(),
            "barn_id": barn_id,
            "horse_id": body.horse_id,
            "horse_name": horse.get("name"),
            "kind": body.kind,
            "message": body.message.strip(),
            "location_id": body.location_id,
            "reported_by_user_id": user["id"],
            "reported_by_name": ch._name(user),
            "reported_by_role": ch._role(user),
            "status": ch.ALERT_OPEN,
            "route": route,
            "recipient_user_ids": recipients,
            "operator_user_ids": operators,
            "created_at": ts,
            "updated_at": ts,
            "acknowledged_at": None,
            "acknowledged_by_user_id": None,
            "acknowledged_by_name": None,
            "escalated_at": None,
            "escalation_recipient_user_ids": [],
        }
        await db[ch.ALERTS_COLLECTION].insert_one(doc)
        await ch.notify_users(
            db, recipients, event_type="community_help.alert",
            title=f"Community alert: {body.kind.replace('_', ' ')} on {horse.get('name') or 'a horse'}",
            summary=f"{doc['reported_by_name']}: {doc['message'][:160]} (acknowledge within {ch.ESCALATION_HOURS}h)",
            barn_id=barn_id, resource_id=doc["id"], horse_ids=[body.horse_id],
        )
        if operators:
            await ch.notify_users(
                db, operators, event_type="community_help.alert_copy",
                title=f"For your information: {body.kind.replace('_', ' ')} on {horse.get('name') or 'a horse'}",
                summary=f"{doc['reported_by_name']}: {doc['message'][:160]} (sent to the horse's trainer or management)",
                barn_id=barn_id, resource_id=doc["id"], horse_ids=[body.horse_id],
            )
        await audit.record(
            action="community_help.alert.created", user=user, request=request, barn_id=barn_id,
            resource_type="community_help_alert", resource_id=doc["id"],
            metadata={"horse_id": body.horse_id, "kind": body.kind, "route": route,
                      "recipients": len(recipients)},
        )
        return {"alert": _safe_alert(doc)}

    @router.post("/alerts/{alert_id}/acknowledge")
    async def acknowledge_alert(alert_id: str, request: Request, user=Depends(get_current_user)):
        barn_id = resolve_barn_id(user)
        _require_reviewer(user, request, "alert.acknowledge")
        alert = await db[ch.ALERTS_COLLECTION].find_one({"id": alert_id, "barn_id": barn_id}, {"_id": 0})
        if not alert:
            raise HTTPException(404, "Alert not found")
        allowed = set(alert.get("recipient_user_ids") or []) | set(alert.get("escalation_recipient_user_ids") or [])
        if user["id"] not in allowed and ch._role(user) not in ch.ESCALATION_ROLES:
            _deny(user, "alert.acknowledge", "This alert was not sent to you", request, alert_id=alert_id)
        if alert.get("status") == ch.ALERT_ACKNOWLEDGED:
            raise HTTPException(409, "Alert already acknowledged")
        ts = ch.iso(ch.now_utc())
        update = {"status": ch.ALERT_ACKNOWLEDGED, "acknowledged_at": ts, "acknowledged_by_user_id": user["id"],
                  "acknowledged_by_name": ch._name(user), "updated_at": ts}
        await care_editor_commands.update_one(db, ch.ALERTS_COLLECTION, {"id": alert_id, "barn_id": barn_id}, {"$set": update})
        await ch.notify_users(
            db, [alert.get("reported_by_user_id")], event_type="community_help.alert_acknowledged",
            title=f"Your alert on {alert.get('horse_name') or 'a horse'} was acknowledged",
            summary=f"{ch._name(user)} acknowledged your {alert.get('kind', 'issue').replace('_', ' ')} alert",
            barn_id=barn_id, resource_id=alert_id, horse_ids=[alert.get("horse_id")],
        )
        await audit.record(
            action="community_help.alert.acknowledged", user=user, request=request, barn_id=barn_id,
            resource_type="community_help_alert", resource_id=alert_id,
            metadata={"kind": alert.get("kind"), "route": alert.get("route"),
                      "was_escalated": bool(alert.get("escalated_at"))},
        )
        return {"alert": _safe_alert({**alert, **update})}

    # -- review queue --------------------------------------------------------------

    @router.get("/review-queue")
    async def review_queue(request: Request, user=Depends(get_current_user)):
        barn_id = resolve_barn_id(user)
        _require_reviewer(user, request, "review_queue")
        await ch.reconcile_stale_pending_reports(db, barn_id)
        reports = await db[ch.REPORTS_COLLECTION].find(
            {"barn_id": barn_id, "status": ch.REPORT_PENDING}, {"_id": 0},
        ).sort("created_at", 1).to_list(500)
        roster = await v2.reviewer_roster(db, barn_id, user) if v2.enabled() else None
        # FF-23-R001: a trainer's queue, alerts and history are their own roster's horses.
        reports = [r for r in reports if v2.roster_covers(roster, r.get("linked_horse_ids"))]
        alerts = await db[ch.ALERTS_COLLECTION].find(
            {"barn_id": barn_id, "status": {"$in": [ch.ALERT_OPEN, ch.ALERT_ACKNOWLEDGED]}}, {"_id": 0},
        ).sort("created_at", -1).to_list(500)
        alerts = [a for a in alerts if v2.roster_covers(roster, [a["horse_id"]] if a.get("horse_id") else [])]
        open_alerts = [a for a in alerts if a.get("status") == ch.ALERT_OPEN]
        acknowledged = [a for a in alerts if a.get("status") == ch.ALERT_ACKNOWLEDGED][:25]
        history = await db[ch.REPORTS_COLLECTION].find(
            {"barn_id": barn_id, "status": {"$in": [ch.REPORT_APPROVED, ch.REPORT_REJECTED]}}, {"_id": 0},
        ).sort("reviewed_at", -1).to_list(25 if roster is None else 500)
        history = [r for r in history if v2.roster_covers(roster, r.get("linked_horse_ids"))][:25]
        horse_ids = sorted({h for r in reports for h in r.get("linked_horse_ids") or []}
                           | {a.get("horse_id") for a in alerts if a.get("horse_id")})
        horses = {}
        if horse_ids:
            for h in await db.horses.find({"barn_id": barn_id, "id": {"$in": horse_ids}},
                                          {"_id": 0, "id": 1, "name": 1}).to_list(500):
                horses[h["id"]] = h.get("name")
        return {
            "counts": {"pending_reports": len(reports), "open_alerts": len(open_alerts),
                       "escalated_alerts": sum(1 for a in open_alerts if a.get("escalated_at"))},
            "reports": [{**_safe_report(r), "can_review": _reviewer_barred(r, user) is None} for r in reports],
            "alerts": [_safe_alert(a) for a in open_alerts + acknowledged],
            "recent_decisions": [_safe_report(r) for r in history],
            "horses": horses,
            "escalation": {"hours": ch.ESCALATION_HOURS,
                           "automation_enabled": ch.escalation_automation_enabled()},
        }

    # ---- G1 WS-E (HLF-118): independent review, recusal and appeal ----

    def _reviewer_barred(report: Dict[str, Any], user: Dict[str, Any]) -> Optional[str]:
        if report.get("reported_by_user_id") == user["id"]:
            return "The reporter cannot review their own report"
        if user["id"] in (report.get("recused_reviewer_ids") or []):
            return "You recused yourself from this report"
        if report.get("appeal") and report["appeal"].get("previous_reviewer_user_id") == user["id"]:
            return "An appeal is reviewed by someone other than the first reviewer"
        return None

    @router.post("/reports/{report_id}/recuse")
    async def recuse_from_report(report_id: str, request: Request, body: Optional[ReviewIn] = None, user=Depends(get_current_user)):
        _require_reviewer(user, request, "report.recuse")
        barn_id = resolve_barn_id(user)
        report = await db[ch.REPORTS_COLLECTION].find_one({"id": report_id, "barn_id": barn_id}, {"_id": 0})
        if not report:
            raise HTTPException(404, "Report not found")
        if report.get("status") != ch.REPORT_PENDING:
            raise HTTPException(409, "Only a pending report takes a recusal")
        await _require_covers(user, request, "report.recuse", report)
        reason = ((body.note if body else None) or "").strip()
        if not reason:
            raise HTTPException(422, "Say why you are recusing")
        ts = ch.iso(ch.now_utc())
        recused = list(report.get("recused_reviewer_ids") or [])
        if user["id"] not in recused:
            recused.append(user["id"])
        recusals = list(report.get("recusals") or []) + [{"user_id": user["id"], "name": user.get("full_name"), "reason": reason[:500], "at": ts}]
        await care_editor_commands.update_one(db, ch.REPORTS_COLLECTION, {"id": report_id, "barn_id": barn_id}, {"$set": {"recused_reviewer_ids": recused, "recusals": recusals}})
        await audit.record(action="community_help.report_recused", user=user, request=request, resource_type="community_help_report",
                           resource_id=report_id, outcome="success", metadata={"reason_present": True}, _db=db)
        return {"ok": True, "recused": True}

    @router.post("/reports/{report_id}/appeal")
    async def appeal_report(report_id: str, request: Request, body: Optional[ReviewIn] = None, user=Depends(get_current_user)):
        """The reporter appeals a rejection once; the report returns to the
        queue for a different reviewer and the second decision is final."""
        barn_id = resolve_barn_id(user)
        report = await db[ch.REPORTS_COLLECTION].find_one({"id": report_id, "barn_id": barn_id}, {"_id": 0})
        if not report:
            raise HTTPException(404, "Report not found")
        if report.get("reported_by_user_id") != user["id"]:
            raise HTTPException(403, "Only the reporter can appeal")
        if report.get("status") != ch.REPORT_REJECTED:
            raise HTTPException(409, "Only a rejected report can be appealed")
        if report.get("appeal"):
            raise HTTPException(409, "This report was already appealed; the second decision is final")
        reason = ((body.note if body else None) or "").strip()
        if not reason:
            raise HTTPException(422, "Say why the decision should be reviewed again")
        task = await db.tasks.find_one({"id": report.get("task_id"), "barn_id": barn_id}, {"_id": 0, "status": 1})
        if task and task.get("status") in ch.TERMINAL_TASK_STATUSES:
            raise HTTPException(409, "This task is already closed, so the report cannot go back for review")
        # FF-23-R003: an appeal re-enters review only if no other report is waiting on the task
        # (including one filed before the task had a review slot).
        other = await db[ch.REPORTS_COLLECTION].find_one(
            {"barn_id": barn_id, "task_id": report.get("task_id"), "status": ch.REPORT_PENDING, "id": {"$ne": report_id}},
            {"_id": 0, "id": 1})
        holder = other["id"] if other else await ch.claim_report_slot(
            db, barn_id=barn_id, task_id=report.get("task_id"), report_id=report_id)
        if holder:
            raise HTTPException(409, {"code": "community_review_pending", "report_id": None if holder == "in_progress" else holder,
                                      "message": "Another report on this task is waiting for review; appeal after it is decided"})
        ts = ch.iso(ch.now_utc())
        appeal = {"reason": reason[:1000], "at": ts, "previous_reviewer_user_id": report.get("reviewed_by_user_id"),
                  "previous_decision": report.get("status"), "previous_note": report.get("review_note")}
        recused = list(report.get("recused_reviewer_ids") or [])
        if report.get("reviewed_by_user_id") and report["reviewed_by_user_id"] not in recused:
            recused.append(report["reviewed_by_user_id"])
        await care_editor_commands.update_one(db, ch.REPORTS_COLLECTION, {"id": report_id, "barn_id": barn_id}, {
            "$set": {"status": ch.REPORT_PENDING, "appeal": appeal, "reviewed_at": None, "reviewed_by_user_id": None, "review_note": None,
                     "recused_reviewer_ids": recused}})
        await db.tasks.update_one({"id": report.get("task_id"), "barn_id": barn_id}, {"$set": {"community_review_state": "pending", "updated_at": ts}})
        reviewers = [uid for uid in await ch.barn_staff_ids(db, barn_id, ch.REVIEWER_ROLES) if uid != report.get("reviewed_by_user_id")]
        await ch.notify_users(db, reviewers, event_type="community_help.report_appealed",
                           title=f"{report.get('reported_by_name')} appealed a rejected report",
                           summary="A different reviewer must decide; the first reviewer is recused.", barn_id=barn_id, resource_id=report_id,
                           task_id=report.get("task_id"), horse_ids=report.get("linked_horse_ids"))
        await audit.record(action="community_help.report_appealed", user=user, request=request, resource_type="community_help_report",
                           resource_id=report_id, outcome="success", metadata={"previous_reviewer_user_id": appeal["previous_reviewer_user_id"]}, _db=db)
        return {"ok": True, "report": _safe_report(await db[ch.REPORTS_COLLECTION].find_one({"id": report_id}, {"_id": 0}))}

    @router.post("/reports/{report_id}/approve")
    async def approve_report(report_id: str, request: Request, body: Optional[ReviewIn] = None,
                             user=Depends(get_current_user)):
        barn_id = resolve_barn_id(user)
        _require_reviewer(user, request, "report.approve")
        report = await db[ch.REPORTS_COLLECTION].find_one({"id": report_id, "barn_id": barn_id}, {"_id": 0})
        if not report:
            raise HTTPException(404, "Report not found")
        task_kind = await db.tasks.find_one({"id": report["task_id"], "barn_id": barn_id},
                                            {"category": 1, "care_instruction_binding_id": 1, "payload.instruction_version_id": 1})
        is_turnout = (task_kind or {}).get("category") in {"turnout_out", "turnout_in"}
        note = ((body.note if body else None) or "").strip() or None
        exact_approved_retry = is_turnout and report.get("status") == ch.REPORT_APPROVED and report.get("reviewed_by_user_id") == user["id"] and report.get("review_note") == note
        if report.get("status") != ch.REPORT_PENDING and not exact_approved_retry:
            raise HTTPException(409, f"Report is not pending review (current: {report.get('status')})")
        if report.get("reported_by_user_id") == user["id"]:
            _deny(user, "report.approve", "You cannot approve your own community report", request,
                  report_id=report_id)
        barred = _reviewer_barred(report, user)
        if barred:
            raise HTTPException(409, barred)
        await _require_covers(user, request, "report.approve", report)
        if v2.enabled() and report.get("status") == ch.REPORT_PENDING:
            # FF-23-R002: approval rechecks the reporter's current membership and scope.
            why = await v2.reporter_still_eligible(db, barn_id, report)
            if why:
                raise HTTPException(409, {"code": "reporter_not_eligible",
                                          "message": why + " Do not approve it; say why it is not approved instead."})
        note = ((body.note if body else None) or "").strip() or None
        # The official record is written HERE, by the reviewer, through the
        # ordinary task-engine completion path — not by the member's report.
        completion_notes = (
            f"Community help: reported by {report.get('reported_by_name')} "
            f"({report.get('reported_by_role')}) at {report.get('reported_at')}; "
            f"approved by {ch._name(user)}."
        )
        if report.get("notes"):
            completion_notes += f" Member note: {report['notes']}"
        if note:
            completion_notes += f" Reviewer note: {note}"
        comp = CompleteBody(
            client_completion_id=f"community-help:{report_id}",
            # When the member did the work (FF-23-R004), else when they reported it.
            completed_at=report.get("performed_at") or report.get("reported_at"),
            outcome=report.get("outcome") or "done",
            payload_actual={
                **(report.get("payload_actual") or {}),
                "community_help": {
                    "report_id": report_id,
                    "reported_by_user_id": report.get("reported_by_user_id"),
                    "reported_by_name": report.get("reported_by_name"),
                    "reported_at": report.get("reported_at"),
                    "approved_by_user_id": user["id"],
                },
            },
            notes=completion_notes[:2000],
        )
        review = {"source": care_editor_commands.guarded_source(ch.REPORTS_COLLECTION, report), "note": note, "request": request} if is_turnout else None
        gate = None
        if v2.gate_enabled() and not is_turnout and report.get("status") == ch.REPORT_PENDING:
            # FF-23-R006 / QR-081: the report satisfies the task only when the
            # performer, the instructions and the evidence support it.
            gate = await v2.completion_gate(db, barn_id, report, task_kind)
        if gate is not None:
            return await _accept_as_factual(report, user, request, note, gate)
        result = await engine.complete_task(report["task_id"], comp, user, server_minted_key=True,
                                            **({"turnout_review": review} if is_turnout else {}))
        if result.get("turnout_report"):
            return {"report": _safe_report(result["turnout_report"]), "task": result.get("task")}
        completion = result.get("completion") or {}
        ts = ch.iso(ch.now_utc())
        update = {"status": ch.REPORT_APPROVED, "reviewed_at": ts, "reviewed_by_user_id": user["id"],
                  "reviewed_by_name": ch._name(user), "review_note": note,
                  "completion_id": completion.get("id"),
                  "superseded_by_staff_completion": bool(result.get("duplicate_note_appended")),
                  "updated_at": ts}
        await care_editor_commands.update_one(db, ch.REPORTS_COLLECTION, {"id": report_id, "barn_id": barn_id},
                                              {"$set": update, "$unset": {"accepted_as": "", "accepted_as_reason": ""}})
        await db.tasks.update_one(
            {"id": report["task_id"], "barn_id": barn_id},
            {"$set": {"community_review_state": "approved", "updated_at": ts}},
        )
        await ch.notify_users(
            db, [report.get("reported_by_user_id")], event_type="community_help.report_approved",
            title=f"Approved: {report.get('task_title')}",
            summary=f"{ch._name(user)} approved your report; it is now on the official record",
            barn_id=barn_id, resource_id=report_id, task_id=report["task_id"], horse_ids=report.get("linked_horse_ids"),
        )
        await audit.record(
            action="community_help.report.approved", user=user, request=request, barn_id=barn_id,
            resource_type="community_help_report", resource_id=report_id,
            metadata={"task_id": report["task_id"], "completion_id": completion.get("id"),
                      "outcome": report.get("outcome"), "reported_by_user_id": report.get("reported_by_user_id"),
                      "superseded_by_staff_completion": update["superseded_by_staff_completion"]},
        )
        return {"report": _safe_report({**report, **update}), "task": result.get("task")}

    async def _accept_as_factual(report, user, request, note, reason):
        """QR-081: accepted, but not a completion. The task goes back to the
        board for staff to record; nothing is written to the official record."""
        barn_id = resolve_barn_id(user)
        task = await db.tasks.find_one({"id": report["task_id"], "barn_id": barn_id}, {"_id": 0, "status": 1})
        if task and task.get("status") in ch.TERMINAL_TASK_STATUSES:
            # FD-52: staff already recorded the task; the report closes as superseded, not accepted.
            raise HTTPException(409, {"code": "task_already_recorded",
                                      "message": "Staff already recorded this task. Refresh the queue; the report closes as recorded by staff."})
        ts = ch.iso(ch.now_utc())
        update = {"status": ch.REPORT_APPROVED, "accepted_as": v2.FACTUAL, "accepted_as_reason": reason,
                  "reviewed_at": ts, "reviewed_by_user_id": user["id"], "reviewed_by_name": ch._name(user),
                  "review_note": note, "completion_id": None, "updated_at": ts}
        changed = await care_editor_commands.update_one(
            db, ch.REPORTS_COLLECTION, {"id": report["id"], "barn_id": barn_id, "status": ch.REPORT_PENDING}, {"$set": update})
        if getattr(changed, "matched_count", 1) != 1:
            raise HTTPException(409, "The report changed before it was accepted")
        # Release the task's review hold. An appealed report no longer carries the
        # task's community_report_id, so a missing id is this report's hold too.
        await db.tasks.update_one(
            {"id": report["task_id"], "barn_id": barn_id,
             "$or": [{"community_report_id": report["id"]}, {"community_report_id": {"$exists": False}}]},
            {"$set": {"updated_at": ts}, "$unset": {"community_review_state": "", "community_report_id": ""}},
        )
        await ch.notify_users(
            db, [report.get("reported_by_user_id")], event_type="community_help.report_accepted_factual",
            title=f"Accepted as a report: {report.get('task_title')}",
            summary=f"{ch._name(user)} accepted your report as a record of what you did. {v2.GATE_REASONS[reason]} Staff will record the task.",
            barn_id=barn_id, resource_id=report["id"], task_id=report["task_id"], horse_ids=report.get("linked_horse_ids"),
        )
        await audit.record(
            action="community_help.report.accepted_factual", user=user, request=request, barn_id=barn_id,
            resource_type="community_help_report", resource_id=report["id"],
            metadata={"task_id": report["task_id"], "reason": reason, "outcome": report.get("outcome"),
                      "reported_by_user_id": report.get("reported_by_user_id")},
        )
        return {"report": _safe_report({**report, **update}), "task": None, "accepted_as": v2.FACTUAL,
                "reason": v2.GATE_REASONS[reason]}

    @router.post("/reports/{report_id}/reject")
    async def reject_report(report_id: str, request: Request, body: Optional[ReviewIn] = None,
                            user=Depends(get_current_user)):
        barn_id = resolve_barn_id(user)
        _require_reviewer(user, request, "report.reject")
        report = await db[ch.REPORTS_COLLECTION].find_one({"id": report_id, "barn_id": barn_id}, {"_id": 0})
        if not report:
            raise HTTPException(404, "Report not found")
        if report.get("status") != ch.REPORT_PENDING:
            raise HTTPException(409, f"Report is not pending review (current: {report.get('status')})")
        barred = _reviewer_barred(report, user)
        if barred:
            raise HTTPException(409, barred)
        await _require_covers(user, request, "report.reject", report)
        note = ((body.note if body else None) or "").strip() or None
        if not note:
            # FF-23-R005: the member is told why their report was not approved.
            raise HTTPException(422, "Say why the report is not approved; the member sees this note.")
        ts = ch.iso(ch.now_utc())
        update = {"status": ch.REPORT_REJECTED, "reviewed_at": ts, "reviewed_by_user_id": user["id"],
                  "reviewed_by_name": ch._name(user), "review_note": note, "updated_at": ts}
        await care_editor_commands.update_one(db, ch.REPORTS_COLLECTION, {"id": report_id, "barn_id": barn_id}, {"$set": update})
        # The task goes back to the board untouched: no completion was ever written.
        await db.tasks.update_one(
            {"id": report["task_id"], "barn_id": barn_id},
            {"$set": {"updated_at": ts}, "$unset": {"community_review_state": "", "community_report_id": ""}},
        )
        await ch.notify_users(
            db, [report.get("reported_by_user_id")], event_type="community_help.report_rejected",
            title=f"Not approved: {report.get('task_title')}",
            summary=(f"{ch._name(user)} did not approve your report" + (f": {note}" if note else "")),
            barn_id=barn_id, resource_id=report_id, task_id=report["task_id"], horse_ids=report.get("linked_horse_ids"),
        )
        await audit.record(
            action="community_help.report.rejected", user=user, request=request, barn_id=barn_id,
            resource_type="community_help_report", resource_id=report_id,
            metadata={"task_id": report["task_id"], "reported_by_user_id": report.get("reported_by_user_id"),
                      "note": note},
        )
        return {"report": _safe_report({**report, **update})}

    # -- escalation (manual pass; the loop lives in core/lifespan.py) -----------------

    @router.post("/escalations/run",
                 dependencies=[Depends(require_capability("barn:manage", get_current_user))])
    async def run_escalations(request: Request, user=Depends(get_current_user)):
        require(user, "barn:manage")
        result = await ch.run_community_help_escalation_tick(db, barn_id=resolve_barn_id(user))
        await audit.record(
            action="community_help.escalation.manual_run", user=user, request=request,
            resource_type="community_help_alert", resource_id="escalation_tick", metadata=result["stats"],
        )
        return result

    from core import care_editor_commands as editors
    for name in ("community_task", "community_alert", "community_review"):
        editors.register_source(router, db, get_current_user, name)
    editors.bind(router, db, get_current_user, "community_task", "report", report_task, model=ReportIn, arguments={"task_id": "subject_id"},
                 project_result=lambda row: {"id": row["report"]["id"], "status": row["report"]["status"]})
    editors.bind(router, db, get_current_user, "community_alert", "alert", create_alert, model=AlertIn,
                 project_result=lambda row: {"id": row["alert"]["id"], "status": row["alert"]["status"], "route": row["alert"].get("route")})
    for action, handler in (("approve", approve_report), ("reject", reject_report), ("recuse", recuse_from_report)):
        editors.bind(router, db, get_current_user, "community_review", action, handler, arguments={"report_id": lambda body, ctx: body.get("record_id")},
                     body_transform=lambda body, ctx: ReviewIn(note=body.get("note")),
                     project_result=lambda row: {"ok": True, "id": (row.get("report") or row).get("id"), "status": (row.get("report") or row).get("status"),
                                                 # FF-23-R006: the reviewer is told when approval did not record the task.
                                                 **({"accepted_as": row["accepted_as"]} if row.get("accepted_as") else {})})
    editors.bind(router, db, get_current_user, "community_review", "acknowledge", acknowledge_alert, arguments={"alert_id": lambda body, ctx: body.get("record_id")},
                 project_result=lambda row: {"ok": True, "id": (row.get("alert") or row).get("id")})

    return router
