"""Community Help, second pass (FF-23-R001/R002/R004/R009/R011).

Behind ``FACILITY_FEATURES=community_help_v2``. Each rule here needs no new
product decision; the ones that do are listed in ``UNAVAILABLE`` instead of
being guessed:

* **R004 factual report.** A member says when the work was done
  (``performed_at``, an instant with an offset, not in the future). Approval
  records that time, not when the report was filed. Recorded values
  (``payload_actual``) are flat scalars only, so a report cannot smuggle a
  nested structure into the official completion.
* **R002 disclosure.** A member's board shows only the horses their scope
  covers and never the staff's task notes. Opting out flags the member's
  waiting reports for the reviewer. Approval rechecks that the reporter is
  still a current, opted-in member whose scope covers the task.
* **R001 review scope.** A trainer reviews reports on horses in their own
  roster; admins and barn managers review the whole barn.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Optional, Set

from fastapi import HTTPException

FEATURE = "community_help_v2"
MAX_PAYLOAD_KEYS = 20
MAX_TEXT = 500
# A phone clock a little ahead is not "in the future"; the time is clamped to now.
CLOCK_SKEW = timedelta(minutes=5)

UNAVAILABLE = {
    "photos": "Photos on a report are not available yet: there is no evidence-retention rule for member photos.",
    "unplanned_work": "Reporting work that has no task is not available yet.",
    "join_modes": "Joining by request or invitation is not available yet; members opt themselves in.",
    "qualifications": "Matching tasks to a member's qualifications is not available yet: there is no qualification rule.",
    "sms_escalation": "Escalation is in-app only until text messaging is activated.",
    "evidence_only_approval": "Approval still records the task as done; whether approval should only accept the evidence is a founder decision.",
}


def enabled() -> bool:
    from core import facility_features
    return facility_features.enabled(FEATURE)


def capabilities(user_is_member: bool, user_is_reviewer: bool) -> Dict[str, Any]:
    on = enabled()
    unavailable = dict(UNAVAILABLE) if on else {}
    if on and gate_enabled():
        unavailable.pop("evidence_only_approval", None)  # QR-081 gate decides (help_completion_gate)
    if on:
        from core import community_help_programs as programs
        if programs.enabled():  # FF-23-R001 / FF-22-R007: join modes and qualifications are on
            unavailable.pop("join_modes", None)
            unavailable.pop("qualifications", None)
    return {"v2": on, "views": ["available", "mine", "helped"] if on else ["available"],
            "is_member": user_is_member, "is_reviewer": user_is_reviewer,
            "unavailable": unavailable}


def performed_at(value: Any, now: Optional[datetime] = None) -> str:
    if not isinstance(value, str) or len(value) > 64:
        raise HTTPException(422, "Say when the work was done (a date and time with its timezone).")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        raise HTTPException(422, "Say when the work was done (a date and time with its timezone).")
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise HTTPException(422, "The time the work was done needs its timezone.")
    now = now or datetime.now(timezone.utc)
    if parsed > now + CLOCK_SKEW:
        raise HTTPException(422, "The time the work was done cannot be in the future.")
    return min(parsed, now).astimezone(timezone.utc).isoformat()


def payload_actual(value: Any) -> Dict[str, Any]:
    if value is None:
        return {}
    if not isinstance(value, dict) or len(value) > MAX_PAYLOAD_KEYS:
        raise HTTPException(422, f"Recorded values must be at most {MAX_PAYLOAD_KEYS} simple fields.")
    out: Dict[str, Any] = {}
    for key, item in value.items():
        if not isinstance(key, str) or not key.strip() or len(key) > 40 or key.startswith("$") or "." in key:
            raise HTTPException(422, "Recorded values need short plain field names.")
        if key == "community_help":
            raise HTTPException(422, "That field name is reserved.")
        if isinstance(item, str):
            if len(item) > MAX_TEXT:
                raise HTTPException(422, f"Each recorded value is at most {MAX_TEXT} characters.")
        elif isinstance(item, bool) or item is None:
            pass
        elif isinstance(item, (int, float)):
            if item != item or item in (float("inf"), float("-inf")):
                raise HTTPException(422, "Recorded numbers must be finite.")
        else:
            raise HTTPException(422, "Recorded values must be text, numbers, yes/no or empty.")
        out[key] = item
    return out


def trim_board_task(task: Dict[str, Any], scope: Dict[str, Any]) -> Dict[str, Any]:
    """The member's view of a task: in-scope horses only, no staff notes."""
    out = dict(task)
    out.pop("notes", None)
    if scope.get("horse_ids") is not None:
        allowed = set(scope["horse_ids"])
        out["linked_horse_ids"] = [h for h in out.get("linked_horse_ids") or [] if h in allowed]
    return out


async def reviewer_roster(db, barn_id: str, user: Dict[str, Any]) -> Optional[Set[str]]:
    """A trainer's roster horses; None for management, who cover the barn."""
    from core import community_help as ch
    if ch._role(user) != "trainer":
        return None
    return set(await ch.trainer_roster_horse_ids(db, barn_id, user.get("id")))


def roster_covers(roster: Optional[Set[str]], horse_ids) -> bool:
    # Work with no horse (a facility task) is on no roster, so any reviewer may decide it.
    return roster is None or not horse_ids or bool(set(horse_ids) & roster)


async def trainer_covers(db, barn_id: str, user: Dict[str, Any], horse_ids) -> bool:
    """Whether a reviewer may decide on these horses. Management covers the
    barn; a trainer covers the horses on their own roster."""
    return roster_covers(await reviewer_roster(db, barn_id, user), horse_ids)


async def flag_withdrawn_reports(db, barn_id: str, user: Dict[str, Any], at: str, *, opted_in: bool = False) -> int:
    """Flag a leaving member's waiting reports; clear the flag when they rejoin."""
    from core import community_help as ch
    key = {"barn_id": barn_id, "reported_by_user_id": user.get("id"), "status": ch.REPORT_PENDING}
    if opted_in:
        result = await db[ch.REPORTS_COLLECTION].update_many(
            {**key, "member_withdrawn_at": {"$exists": True}}, {"$unset": {"member_withdrawn_at": ""}, "$set": {"updated_at": at}})
    else:
        result = await db[ch.REPORTS_COLLECTION].update_many(key, {"$set": {"member_withdrawn_at": at, "updated_at": at}})
    return int(getattr(result, "modified_count", 0) or 0)


def _instant(value: Any) -> Optional[datetime]:
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


async def check_report_input(db, barn_id: str, user: Dict[str, Any], task: Optional[Dict[str, Any]],
                             data: Dict[str, Any]) -> Dict[str, Any]:
    """R004 checks on a member's report, run before anything is claimed.
    The work cannot predate the task or the member's joining the program."""
    from core import community_help as ch
    done = performed_at(data.get("performed_at"))
    when = _instant(done)
    membership = await ch.membership_for(db, barn_id, user)
    floors = [("the task was created", _instant((task or {}).get("created_at"))),
              ("you joined community help", _instant(membership.get("opted_in_at")))]
    for label, floor in floors:
        if floor is not None and when < floor:
            raise HTTPException(422, f"The time the work was done is before {label}.")
    return {"performed_at": done, "payload_actual": payload_actual(data.get("payload_actual"))}


async def check_review(db, barn_id: str, user: Dict[str, Any], action: str, report: Dict[str, Any]) -> None:
    """R001/R002 checks on a review decision, run before anything is claimed."""
    from core import community_help as ch
    if action not in {"approve", "reject", "recuse"}:
        return
    if not await trainer_covers(db, barn_id, user, report.get("linked_horse_ids")):
        raise HTTPException(403, "This report is about horses outside your roster")
    if action == "approve" and report.get("status") == ch.REPORT_PENDING and gate_enabled():
        task = await db.tasks.find_one({"id": report.get("task_id"), "barn_id": barn_id}, {"_id": 0, "status": 1})
        if task and task.get("status") in ch.TERMINAL_TASK_STATUSES:
            raise HTTPException(409, {"code": "task_already_recorded",
                                      "message": "Staff already recorded this task. Refresh the queue; the report closes as recorded by staff."})
    if action == "approve" and report.get("status") == ch.REPORT_PENDING:
        why = await reporter_still_eligible(db, barn_id, report)
        if why:
            raise HTTPException(409, {"code": "reporter_not_eligible",
                                      "message": why + " Do not approve it; say why it is not approved instead."})


async def _reporter_in_barn(db, barn_id: str, reporter: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """The reporter as they act in this barn: their home role there, or the
    role an active membership gives them in a second barn (FD-50)."""
    if reporter.get("barn_id") == barn_id:
        return reporter
    membership = await db.account_memberships.find_one(
        {"user_id": reporter.get("id"), "membership_status": "active", "account_type": "facility",
         "$or": [{"barn_id": barn_id}, {"account_id": barn_id}], "source": {"$ne": "users_mirror"}}, {"_id": 0, "role": 1})
    if not membership:
        return None
    return {**reporter, "barn_id": barn_id, "role": membership.get("role") or reporter.get("role")}


async def reporter_still_eligible(db, barn_id: str, report: Dict[str, Any]) -> Optional[str]:
    """None when the reporter may still have this report approved, else why not."""
    from core import community_help as ch
    from core.account_memberships import PRINCIPAL_STATUS_PROJECTION, principal_is_current
    reporter = await db.users.find_one({"id": report.get("reported_by_user_id")},
                                       {**PRINCIPAL_STATUS_PROJECTION, "id": 1, "role": 1, "barn_id": 1, "full_name": 1})
    if not reporter or not principal_is_current(reporter):
        return "The member who reported this no longer has an active account."
    reporter = await _reporter_in_barn(db, barn_id, reporter)
    if reporter is None:
        return "The member who reported this is no longer a member of this barn."
    scope = await ch.resolve_member_scope(db, barn_id, reporter)
    if not ch.scope_is_active(scope):
        return "The member who reported this has left community help."
    task = await db.tasks.find_one({"id": report.get("task_id"), "barn_id": barn_id}, {"_id": 0, "linked_horse_ids": 1})
    if task is not None and not ch.task_in_scope(scope, task):
        return "This task is no longer in the member's community help scope."
    return None


# -- FF-23-R006 / QR-081: when an accepted report satisfies its task -----------
#
# Behind its own switch, FACILITY_FEATURES=help_completion_gate. QR-081 (accepted):
# "An accepted report may satisfy a matching care task only when performer
# authorization, applicable instructions and completion evidence support the
# outcome. Otherwise it remains a factual report. Review does not retroactively
# authorize the work." Care's partial-progress rules (#589) are unchanged.

GATE_FEATURE = "help_completion_gate"
FACTUAL = "factual_report"
GATE_REASONS = {
    "instruction_bound": "The task follows a versioned care instruction that a member report cannot confirm.",
    "no_completion_time": "The report does not say when the work was done.",
}


def gate_enabled() -> bool:
    """The gate works with community_help_v2: v2 records when the work was
    done and refuses approval for a reporter who is no longer eligible, so
    performer authorization is checked before the gate runs."""
    from core import facility_features
    return facility_features.enabled(GATE_FEATURE) and enabled()


async def completion_gate(db, barn_id: str, report: Dict[str, Any], task: Optional[Dict[str, Any]]) -> Optional[str]:
    """None when the accepted report may satisfy its task, else the reason it stays factual."""
    task = task or {}
    if task.get("care_instruction_binding_id") or (task.get("payload") or {}).get("instruction_version_id"):
        return "instruction_bound"
    if not report.get("performed_at"):
        return "no_completion_time"
    return None
