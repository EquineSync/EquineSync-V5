"""Offboarding apply for one staff member (FF-22-R008), behind FACILITY_FEATURES=offboarding.

Management confirms the preview it reviewed (``preview_version``), names a current staff member to take the
work over and gives a reason. In this order, so that a refusal moves nothing:

1. the preview is unchanged and Identity's read-only guard passes (core/barn_staff_end.check_barn_staff_end:
   not yourself, not the barn's owner, not its last management account);
2. the person's work moves to the replacement, each kind only through its own governed path: routines'
   default assignee (no governed path exists: set here and audited), open tasks
   (care_task_reassignment.reassign), open maintenance issues (facility_maintenance.act "assign") and open
   event duties (training_event_duties.assign), each with a request id derived from this run, so a re-run
   replays rather than repeats;
3. turnout designations they hold or gave end (Facilities' own; Identity does not cover them);
4. Identity ends their staff membership here (core/barn_staff_end.end_barn_staff_membership), which also ends
   their staff grants, billing-program grants and delegations here and, for home-barn staff, moves the account
   to a private workspace (founder, 31 Oct 2026). Rider or parent roles here stay (founder, 31 Oct 13:19Z);
5. once that end has landed, a trainer's horse grants and client links here end and their community help program
   turns off. Identity leaves owner horse grants alone; this is the exception (founder, Facilities session, 4 Nov 2026,
   received before 19:52:01Z: "Yes, add it"). The 25 Oct rule is about a granter ending; this is the holder leaving, so
   only what they hold ends: what they gave as an owner stays. It runs after the end because a barn can't give an
   owner's grant back if the end then fails, and on every path that finds the end landed, so a run stopped between the
   two finishes it. Without this a re-invite would bring it all back, and program members would keep their scope.

What has no governed path is left where it is and listed for a person to finish, never rewritten here:
staff tasks and shifts (edited on their module pages), handoffs (a record of what the person reported), an
open time entry, care-provider assignments (revoked separately) and training enrollments (never ended here: ending
one touches neither billing nor the owner). Unresolved work stays actionable.

If step 5 can't finish, the outcome is "connections_open": the access has ended and the run stays open. By then the
person can't be picked, so ``unfinished`` lists any open run whose person was left part way, and ``finish`` completes it. Someone back on staff is not listed: their access is current, and a fresh
offboarding is how it ends. A run is keyed by its request id: a finished run replays its result; one that stopped part way resumes, since
every step above is safe to repeat. If a governed path refuses an item, the run stops before step 4 (outcome
"work_refused") unless management confirms ``end_even_if_refused``. Needs IDENTITY_FEATURES=barn_staff_end as
well; without it nothing moves.
"""
from __future__ import annotations

import hashlib
import logging
import re
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from fastapi import HTTPException

from core import audit, barn_scope, facility_features
from core import staff_offboarding as so

logger = logging.getLogger(__name__)
RUNS = "staff_offboarding_runs"
MOVABLE = {"task_template", "task", "maintenance_issue", "event_duty"}
MOVABLE_COLLECTIONS = {"task_templates", "tasks", "maintenance_issues", "training_event_duties"}
MAX_PASSES = 20
_REQUEST_ID = re.compile(r"^[A-Za-z0-9_-]{6,128}$")
LEFT_HOW = {
    "staff_task": "Edit the task assignment on Staff Tasks.",
    "handoff": "Complete or review the handoff; it records what this person reported.",
    "shift": "Edit or remove the shift on Staff Scheduling.",
    "open_time_entry": "Close the open time entry on the Time Clock.",
    "provider_assignment": "Revoke the care-provider assignment on the horse's record.",
    "training_enrollment": "This stays in place. Ending their access doesn't end it.",
}
CONNECTIONS_OPEN = "connections_open"


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _item_request_id(run_id: str, kind: str, item_id: Any) -> str:
    return "off_" + hashlib.sha256(f"{run_id}|{kind}|{item_id}".encode()).hexdigest()[:32]


def _refused(error: Exception) -> Dict[str, Any]:
    detail = getattr(error, "detail", None)
    if isinstance(detail, dict):
        return {"code": detail.get("code"), "message": detail.get("message") or detail.get("detail")}
    return {"code": getattr(error, "status_code", None), "message": str(detail or error)[:300]}


def _identity_error(error: Exception) -> HTTPException:
    from core import barn_staff_end as bse
    if isinstance(error, bse.BarnStaffEndDisabled):
        return HTTPException(409, {"code": "identity_switch_off",
                                   "message": "Ending a staff membership is not switched on (IDENTITY_FEATURES=barn_staff_end)."})
    if isinstance(error, PermissionError):
        return HTTPException(403, {"code": "not_permitted", "message": str(error)})
    if isinstance(error, LookupError):
        return HTTPException(404, "No such account")
    return HTTPException(422, str(error))


async def _move_routines(db, barn_id, uid, replacement, run_id, actor, moved) -> None:
    # Routines first: tasks the materializer makes from now on carry the new default.
    rows = await db.task_templates.find({"barn_id": barn_id, "default_assignee_user_id": uid, "active": {"$ne": False}},
                                        {"_id": 0, "id": 1, "title": 1}).to_list(so.LIMIT)
    for t in rows:
        changed = await db.task_templates.update_one(
            {"barn_id": barn_id, "id": t["id"], "default_assignee_user_id": uid},
            {"$set": {"default_assignee_user_id": replacement, "updated_at": _now()}})
        if getattr(changed, "modified_count", 0):
            await audit.record(action="task_template.default_assignee_changed", user=actor, barn_id=barn_id,
                               resource_type="task_template", resource_id=t["id"], _db=db,
                               metadata={"from": uid, "to": replacement, "staff_offboarding_run": run_id})
        moved.append({"kind": "task_template", "id": t["id"], "label": t.get("title") or "Routine"})


async def _duties_movable(db, actor, barn_id, replacement) -> None:
    """Event duties move through training_event_duties.assign, which needs training:write and a replacement whose
    home barn is this one: say so before anything moves, rather than stop half way."""
    from core import training_features
    from core.permissions import require_permission
    if not training_features.enabled(training_features.EVENTS):
        return
    try:
        require_permission(actor, "training:write")
    except HTTPException:
        raise HTTPException(422, {"code": "duties_need_training_write", "message": "This person has event duties, which "
                                  "a barn manager or trainer moves. Ask one to run this, or move the duties first."}) from None
    home = await db.users.find_one({"id": replacement}, {"_id": 0, "barn_id": 1})
    if (home or {}).get("barn_id") != barn_id:
        raise HTTPException(422, {"code": "duties_need_home_staff", "message": "Event duties can only go to staff whose "
                                  "home barn is this one. Choose another replacement, or move the duties first."})


async def _move_tasks(db, barn_id, uid, replacement, reason, run_id, actor, work, moved, refused, left) -> None:
    from core import care_task_reassignment as ctr
    tasks = [w for w in work if w["kind"] == "task"]
    if not ctr.enabled():
        left.extend({**w, "how": "Reassign the task on Today's Tasks (care reassignment is not switched on)."} for w in tasks)
        return
    from task_engine import DEFAULT_TENANT_ID, TERMINAL_TASK_STATUSES, ReassignBody, TaskEngine
    engine = TaskEngine(db)
    for w in tasks:
        body = ReassignBody(assignee_user_id=replacement, reason=reason[:500], expected_assignee_user_id=uid,
                            client_reassign_id=_item_request_id(run_id, "task", w["id"]))
        try:
            await ctr.reassign(db, engine, user=actor, barn_id=barn_id, body=body,
                               scope={"id": w["id"], "tenant_id": DEFAULT_TENANT_ID, "barn_id": barn_id},
                               terminal_statuses=TERMINAL_TASK_STATUSES)
            moved.append({"kind": "task", "id": w["id"], "label": w["label"]})
        except HTTPException as error:
            refused.append({"kind": "task", "id": w["id"], "label": w["label"], **_refused(error)})


async def _move_issues(db, barn_id, uid, replacement, run_id, actor, work, moved, refused, left) -> None:
    from core import facility_maintenance as fm
    issues = [w for w in work if w["kind"] == "maintenance_issue"]
    if not facility_features.enabled(facility_features.MAINTENANCE):
        left.extend({**w, "how": "Reassign the issue on Maintenance."} for w in issues)
        return
    for w in issues:
        current = await db[fm.ISSUES].find_one({"barn_id": barn_id, "id": w["id"]}, {"_id": 0, "version": 1}) or {}
        try:
            result = await fm.act(db, actor, w["id"], {"action": "assign", "assignee_id": replacement,
                                                       "version": current.get("version"),
                                                       "request_id": _item_request_id(run_id, "issue", w["id"])})
            if not result.get("replayed"):
                await audit.record(action="facility_maintenance.assign", user=actor, barn_id=barn_id,
                                   resource_type="facility_maintenance_issue", resource_id=w["id"], _db=db,
                                   metadata={"to": replacement, "staff_offboarding_run": run_id})
            moved.append({"kind": "maintenance_issue", "id": w["id"], "label": w["label"]})
        except HTTPException as error:
            refused.append({"kind": "maintenance_issue", "id": w["id"], "label": w["label"], **_refused(error)})


async def _move_duties(db, barn_id, uid, replacement, run_id, actor, work, moved, refused, left) -> None:
    from core import training_event_duties as ted
    from core import training_features
    duties = [w for w in work if w["kind"] == "event_duty"]
    if not training_features.enabled(training_features.EVENTS):
        left.extend({**w, "how": "Reassign the duty on the event."} for w in duties)
        return
    for w in duties:
        # One event's duties share a version: read it before each item.
        record = await db[ted.DUTIES].find_one({"barn_id": barn_id, "event_id": w["event_id"]}, {"_id": 0, "version": 1}) or {}
        try:
            await ted.assign(db, actor, w["event_id"], w["id"], {"assignee": {"user_id": replacement},
                                                                 "version": record.get("version"),
                                                                 "request_id": _item_request_id(run_id, "duty", w["id"])})
            await audit.record(action="training_event.duty_assigned", user=actor, barn_id=barn_id,
                               resource_type="training_event", resource_id=w["event_id"], _db=db,
                               metadata={"item_id": w["id"], "to": replacement, "staff_offboarding_run": run_id})
            moved.append({"kind": "event_duty", "id": w["id"], "label": w["label"], "event_id": w["event_id"]})
        except HTTPException as error:
            refused.append({"kind": "event_duty", "id": w["id"], "label": w["label"], **_refused(error)})


async def _end_designations(db, barn_id, uid, run_id, actor) -> Dict[str, int]:
    from core import turnout_plans
    now, ended = _now(), {}
    for side, field in (("held", "user_id"), ("given", "designated_by")):
        rows = await db[turnout_plans.DESIGNEES].find({"barn_id": barn_id, field: uid, "revoked_at": None},
                                                      {"_id": 0, "user_id": 1, "designated_by": 1}).to_list(so.LIMIT)
        result = await db[turnout_plans.DESIGNEES].update_many(
            {"barn_id": barn_id, field: uid, "revoked_at": None}, {"$set": {"revoked_at": now, "revoked_by": actor.get("id")}})
        for r in rows:
            await audit.record(action="turnout_plans.designee_revoked", user=actor, barn_id=barn_id,
                               resource_type="turnout_plan_designee", resource_id=r.get("user_id"), _db=db,
                               metadata={"designated_by": r.get("designated_by"), "staff_offboarding_run": run_id})
        ended[side] = int(getattr(result, "modified_count", 0) or 0)
    return ended


async def _end_trainer_connections(db, barn_id, uid, run_id, actor, request) -> Dict[str, int]:
    """Step 5: only after Identity's end has landed. Safe to repeat."""
    from core import community_help as ch
    from core import trainer_authority, trainer_clients
    from core.tenancy import find_barn_doc
    barn_name = ((await find_barn_doc(db, barn_id, {"_id": 0, "name": 1})) or {}).get("name") or "this barn"
    grants = await trainer_authority.end_held_here(db, barn_id, uid, barn_name, run_id)
    links = await trainer_clients.end_for_trainer_here(db, barn_id, uid, actor.get("id"), barn_name, run_id)
    programs = 0
    if (await ch.trainer_settings(db, barn_id, uid)).get("enabled"):
        await ch.set_program_enabled(db, barn_id=barn_id, scope="trainer", enabled=False, actor=actor, trainer_user_id=uid,
                                     request=request)
        programs = 1
    ended = {"grants": grants, "links": links, "programs": programs}
    if any(ended.values()):
        await audit.record(action="staff_offboarding.trainer_connections_ended", user=actor, request=request, barn_id=barn_id,
                           resource_type="user", resource_id=uid, _db=db, metadata={**ended, "staff_offboarding_run": run_id})
    return ended


async def _connections_after_end(db, barn_id, uid, run_id, actor, request) -> Optional[Dict[str, int]]:
    """The end has landed, so this mustn't read as nothing having happened: once more, then None for the caller to report."""
    for _ in range(2):
        try:
            return await _end_trainer_connections(db, barn_id, uid, run_id, actor, request)
        except Exception:  # noqa: BLE001 - every part is safe to repeat
            logger.exception("staff offboarding %s: ending trainer connections failed", run_id)
    return None


async def _finish_connections(db, run, barn_id, user, request) -> Dict[str, Any]:
    """A run whose end landed earlier: finish step 5, keeping what the run already reported."""
    run_key, staff_id, request_id, prior = run["_id"], run.get("staff_user_id"), run.get("request_id"), run.get("result") or {}
    connections = await _connections_after_end(db, barn_id, staff_id, request_id, user, request)
    if connections is None:
        result = {**prior, "outcome": CONNECTIONS_OPEN, "request_id": request_id, "trainer_connections_ended": {}}
        await db[RUNS].update_one({"_id": run_key}, {"$set": {"result": result}})
        return result
    result = {**prior, "outcome": "ended_previously", "request_id": request_id, "trainer_connections_ended": connections}
    await db[RUNS].update_one({"_id": run_key}, {"$set": {"state": "completed", "completed_at": _now(), "result": result}})
    if prior.get("outcome") in (None, CONNECTIONS_OPEN):  # the earlier call never recorded an end
        await audit.record(action="staff_offboarding.applied", user=user, request=request, barn_id=barn_id,
                           resource_type="user", resource_id=staff_id, _db=db,
                           metadata={"outcome": "ended_previously", "request_id": request_id, **connections})
    return result


async def _left_part_way(db, barn_id: str, uid: Any) -> bool:
    """Identity's end stopped part way, or they're no longer staff here yet a horse grant, client link or community help
    program of theirs is still open."""
    from core import barn_staff_end as bse
    from core import community_help as ch
    from core import trainer_authority, trainer_clients
    person = await db.users.find_one({"id": uid}, {"_id": 0}) or {"id": uid}
    if await bse.resumable(db, person, barn_id):
        return True
    if await bse.membership_here(db, person, barn_id) is not None:
        return False
    held = {"barn_id": barn_id, "trainer_user_id": uid}
    return bool(await db[trainer_authority.GRANTS].find_one({**held, "active": True}, {"_id": 1})
                or await db[trainer_clients.LINKS].find_one({**held, "live": True}, {"_id": 1})
                or (await ch.trainer_settings(db, barn_id, uid)).get("enabled"))


async def unfinished(db, user, barn_id: str) -> List[Dict[str, Any]]:
    """Who was left part way: they've left the staff list, so the card can't pick them."""
    from core import barn_staff_end as bse
    barn_scope.require_barn_management(user, "Only barn management may offboard staff.")
    if not bse.enabled():
        return []
    open_runs: Dict[str, str] = {}
    async for run in db[RUNS].find({"barn_id": barn_id, "state": "running"}, {"_id": 0, "staff_user_id": 1, "request_id": 1}):
        uid = run.get("staff_user_id")
        if uid not in open_runs and await _left_part_way(db, barn_id, uid):
            open_runs[uid] = run.get("request_id")
    names = {u["id"]: u.get("full_name") for u in await db.users.find(
        {"id": {"$in": sorted(open_runs)}}, {"_id": 0, "id": 1, "full_name": 1}).to_list(None)}
    return [{"id": uid, "name": names.get(uid) or "Member", "request_id": rid} for uid, rid in open_runs.items()]


async def finish(db, user, barn_id: str, body: Dict[str, Any], request=None) -> Dict[str, Any]:
    from core import barn_staff_end as bse
    barn_scope.require_barn_management(user, "Only barn management may offboard staff.")
    if not bse.enabled():
        raise _identity_error(bse.BarnStaffEndDisabled())
    request_id = body.get("request_id")
    run = await db[RUNS].find_one({"_id": f"{barn_id}:{request_id}", "state": "running"}) if isinstance(request_id, str) else None
    if not run or not await _left_part_way(db, barn_id, run.get("staff_user_id")):
        raise HTTPException(404, "Nothing is waiting to finish for that run.")
    try:
        checked = await bse.check_barn_staff_end(db, person={"id": run.get("staff_user_id")}, barn_id=barn_id, actor=user,
                                                 reason=run.get("reason"))
    except (bse.BarnStaffEndDisabled, PermissionError, LookupError, ValueError) as error:
        raise _identity_error(error) from None
    if checked["resuming"]:  # Identity's end never finished: apply's resume path does that, then step 5
        return await apply(db, user, barn_id, {k: run.get(k) for k in ("staff_user_id", "replacement_user_id", "reason", "request_id")},
                           request=request)
    return await _finish_connections(db, run, barn_id, user, request)


async def _end(db, bse, staff_id, barn_id, actor, reason, request) -> Dict[str, Any]:
    try:
        return await bse.end_barn_staff_membership(db, person={"id": staff_id}, barn_id=barn_id, actor=actor,
                                                   reason=reason, request=request)
    except (bse.BarnStaffEndDisabled, PermissionError, LookupError, ValueError) as error:
        return {"outcome": "not_ended", **_refused(_identity_error(error))}
    except Exception:  # noqa: BLE001 - Identity's end is safe to repeat: once more before reporting
        try:
            return await bse.end_barn_staff_membership(db, person={"id": staff_id}, barn_id=barn_id, actor=actor,
                                                       reason=reason, request=request)
        except Exception as error:  # noqa: BLE001
            return {"outcome": "not_ended", "code": "identity_failed", "message": str(error)[:300]}


async def apply(db, user: Dict[str, Any], barn_id: str, body: Dict[str, Any], request=None) -> Dict[str, Any]:
    from core import barn_staff_end as bse
    barn_scope.require_barn_management(user, "Only barn management may offboard staff.")
    staff_id, replacement = body.get("staff_user_id"), body.get("replacement_user_id")
    reason = (body.get("reason") or "").strip() if isinstance(body.get("reason"), str) else ""
    request_id = body.get("request_id")
    if not isinstance(request_id, str) or not _REQUEST_ID.match(request_id):
        raise HTTPException(422, "request_id must be 6 to 128 letters, digits, '-' or '_'.")
    if not reason or len(reason) > 500:
        raise HTTPException(422, "Give a reason of up to 500 characters.")
    run_key = f"{barn_id}:{request_id}"
    run = await db[RUNS].find_one({"_id": run_key})
    if run and (run.get("staff_user_id") != staff_id or run.get("replacement_user_id") != replacement
                or run.get("reason") != reason):
        raise HTTPException(409, {"code": "request_id_reused", "message": "This request id was used for another offboarding."})
    if run and run.get("state") == "completed":
        return {**run["result"], "replayed": True}
    try:
        checked = await bse.check_barn_staff_end(db, person={"id": staff_id}, barn_id=barn_id, actor=user, reason=reason)
    except (bse.BarnStaffEndDisabled, PermissionError, LookupError, ValueError) as error:
        raise _identity_error(error) from None
    if checked["resuming"]:
        # Identity's home move landed on an earlier call but its end did not finish: the person is no longer this
        # barn's home staff (so there is no preview to read); only Identity's end, which is safe to repeat, remains.
        # Its turnout designations end here too (Identity does not cover them; safe to repeat).
        designations = await _end_designations(db, barn_id, staff_id, request_id, user)
        ended = await _end(db, bse, staff_id, barn_id, user, reason, request)
        outcome = "ended" if ended.get("outcome") in ("ended", "not_a_member") else "work_moved_not_ended"
        connections: Dict[str, int] = {}
        if outcome != "work_moved_not_ended":
            from core import staff_reviews  # their "review shared with you" notices end with their access here
            await staff_reviews.clear_notices(db, barn_id, user_id=staff_id)
            connections = await _connections_after_end(db, barn_id, staff_id, request_id, user, request)
            if connections is None:
                outcome, connections = CONNECTIONS_OPEN, {}
        result = {"outcome": outcome, "identity": ended, "moved": [], "refused": [], "left": [],
                  "turnout_designations_ended": designations, "trainer_connections_ended": connections,
                  "truncated": [], "request_id": request_id,
                  "note": "The person is no longer this barn's home staff, so their work here was not re-read."}
        await db[RUNS].update_one(
            {"_id": run_key},
            {"$setOnInsert": {"barn_id": barn_id, "request_id": request_id, "staff_user_id": staff_id,
                              "replacement_user_id": replacement, "reason": reason, "started_at": _now(),
                              "started_by": user.get("id")},
             "$set": {"state": "completed" if outcome == "ended" else "running", "result": result,
                      **({"completed_at": _now()} if outcome == "ended" else {})}},
            upsert=True)
        await audit.record(action="staff_offboarding.applied", user=user, request=request, barn_id=barn_id,
                           resource_type="user", resource_id=staff_id, _db=db,
                           **({"outcome": "partial"} if outcome == CONNECTIONS_OPEN else {}),
                           metadata={"outcome": outcome, "resumed_identity_end": True, "request_id": request_id,
                                     "reason": reason})
        return result
    if checked["membership_here"] is None:
        if run:  # Identity's end landed on an earlier call that did not record it
            return await _finish_connections(db, run, barn_id, user, request)
        return {"outcome": "not_staff_here", "moved": [], "refused": [], "left": [], "request_id": request_id}
    # Fresh or resumed, management confirms what is assigned now, and the replacement is current staff now.
    current = await so.preview(db, user, barn_id, staff_id)
    if body.get("preview_version") != current["preview_version"]:
        raise HTTPException(409, {"code": "preview_changed", "message": "This person's access or work changed. "
                                  "Review the current preview.", "preview": current})
    movable = (any(w["kind"] in MOVABLE for w in current["open_work"])
               or bool(set(current["truncated"]) & MOVABLE_COLLECTIONS))
    candidates = {p["id"]: p for p in current["replacement_candidates"]}
    if (movable or replacement) and replacement not in candidates:
        raise HTTPException(422, "Choose a current staff member of this barn to take the work over.")
    if movable and any(w["kind"] == "event_duty" for w in current["open_work"]):
        await _duties_movable(db, user, barn_id, replacement)
    if not run:
        run = {"_id": run_key, "barn_id": barn_id, "request_id": request_id, "staff_user_id": staff_id,
               "replacement_user_id": replacement, "reason": reason, "state": "running", "started_at": _now(),
               "started_by": user.get("id")}
        await db[RUNS].insert_one(run)
    moved: List[Dict[str, Any]] = []
    refused: List[Dict[str, Any]] = []
    left: List[Dict[str, Any]] = []
    if replacement:
        # Reads stop at so.LIMIT per kind, newest first: move in passes until nothing movable is left or a pass
        # moves nothing (what a governed path refused is not tried again in this call).
        for _ in range(MAX_PASSES):
            cut: set = set()
            tried = {(r["kind"], r["id"]) for r in refused}
            work = [w for w in await so._work(db, barn_id, staff_id, cut) if (w["kind"], w["id"]) not in tried]
            before = len(moved)
            await _move_routines(db, barn_id, staff_id, replacement, request_id, user, moved)
            await _move_tasks(db, barn_id, staff_id, replacement, reason, request_id, user, work, moved, refused, left)
            await _move_issues(db, barn_id, staff_id, replacement, request_id, user, work, moved, refused, left)
            await _move_duties(db, barn_id, staff_id, replacement, request_id, user, work, moved, refused, left)
            if not (cut & MOVABLE_COLLECTIONS) or len(moved) == before:
                break
    cut = set()
    work = await so._work(db, barn_id, staff_id, cut)
    scheduled = await so._schedule(db, barn_id, staff_id, cut)
    enrollments = await so._enrollments(db, barn_id, staff_id, cut)
    access = await so._access(db, barn_id, staff_id, cut)
    left = list({(i["kind"], i["id"]): i for i in left}.values())  # a switched-off module's items, once
    moved = list({(i["kind"], i["id"]): i for i in moved}.values())  # a pass may replay an item
    # What a module reported as moved (or replayed) is checked against what is still assigned: nothing movable
    # may stay with someone who is about to leave unless it is listed as left or refused.
    accounted = {(i["kind"], i["id"]) for i in refused + left}
    for w in work:
        if w["kind"] in MOVABLE and (w["kind"], w["id"]) not in accounted:
            moved = [m for m in moved if (m["kind"], m["id"]) != (w["kind"], w["id"])]
            refused.append({"kind": w["kind"], "id": w["id"], "label": w["label"], "code": "still_assigned",
                            "message": "Still assigned to this person. Move it by hand, or run again with a new "
                                       "request id."})
    if cut & MOVABLE_COLLECTIONS and not refused and replacement:
        refused.append({"kind": "more", "id": None, "label": "More work than one run reads", "code": "more_than_limit",
                        "message": "Run again with the same request id to move the rest."})
    how = {**LEFT_HOW, "training_enrollment": so.enrollments_note(one=True)}
    left.extend({**w, "how": how[w["kind"]]} for w in work + scheduled + enrollments if w["kind"] in how)
    left.extend({**g, "how": LEFT_HOW["provider_assignment"]} for g in access["received"]
                if g["kind"] == "provider_assignment")
    if refused and not body.get("end_even_if_refused"):
        # Work a governed path refused would stay with someone who can no longer act on it: stop before the
        # end, so management fixes it and runs again (same request id), or confirms ending anyway.
        result = {"outcome": "work_refused", "identity": None, "moved": moved, "refused": refused, "left": left,
                  "turnout_designations_ended": {}, "trainer_connections_ended": {}, "truncated": sorted(cut),
                  "request_id": request_id}
        await audit.record(action="staff_offboarding.applied", user=user, request=request, barn_id=barn_id,
                           resource_type="user", resource_id=staff_id, _db=db, outcome="partial",
                           metadata={"outcome": "work_refused", "moved": len(moved), "refused": len(refused),
                                     "request_id": request_id})
        return result
    designations = await _end_designations(db, barn_id, staff_id, request_id, user)
    ended = await _end(db, bse, staff_id, barn_id, user, reason, request)
    outcome = {"ended": "ended", "not_a_member": "ended_previously"}.get(ended.get("outcome"), "work_moved_not_ended")
    connections = {}
    if outcome != "work_moved_not_ended":
        from core import staff_reviews  # their "review shared with you" notices end with their access here
        await staff_reviews.clear_notices(db, barn_id, user_id=staff_id)
        connections = await _connections_after_end(db, barn_id, staff_id, request_id, user, request)
        if connections is None:
            outcome, connections = CONNECTIONS_OPEN, {}
    result = {"outcome": outcome, "identity": ended, "moved": moved, "refused": refused, "left": left,
              "turnout_designations_ended": designations, "trainer_connections_ended": connections,
              "truncated": sorted(cut), "request_id": request_id}
    if outcome == CONNECTIONS_OPEN:  # kept on the run: what moved stays reported, and ``unfinished`` finds it
        await db[RUNS].update_one({"_id": run_key}, {"$set": {"result": result}})
    elif outcome != "work_moved_not_ended":
        await db[RUNS].update_one({"_id": run_key}, {"$set": {"state": "completed", "completed_at": _now(), "result": result}})
    await audit.record(action="staff_offboarding.applied", user=user, request=request, barn_id=barn_id,
                       resource_type="user", resource_id=staff_id, _db=db,
                       **({"outcome": "partial"} if outcome == CONNECTIONS_OPEN else {}),
                       metadata={"outcome": outcome, "replacement_user_id": replacement, "moved": len(moved),
                                 "refused": len(refused), "left": len(left), "request_id": request_id,
                                 "reason": reason})
    return result
